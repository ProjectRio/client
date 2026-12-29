// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include "UICommon/RioGameHashCache.h"

#include <algorithm>
#include <chrono>
#include <filesystem>
#include <limits>
#include <memory>
#include <sstream>
#include <string_view>
#include <system_error>
#include <utility>

#include <fmt/format.h>

#include "Common/FileUtil.h"
#include "Common/Logging/Log.h"
#include "Common/StringUtil.h"
#include "Common/Thread.h"

#include "DiscIO/Volume.h"

namespace UICommon
{
// Change this when the cache's format or what CalculateRioGameHash hashes changes
static constexpr std::string_view CACHE_HEADER = "RioGameHashCache 1";

// How long to wait before trying again when a file changed while it was being hashed
static constexpr std::chrono::seconds RETRY_DELAY{2};

// Reading a damaged copy over and over would slow down the disk for nothing
static constexpr int MAX_UNREADABLE_RETRIES = 5;

static RioGameHashCache::State GetHashState(const DiscIO::RioGameHash& hash)
{
  if (hash.status != DiscIO::RioGameHash::HashStatus::Complete)
    return RioGameHashCache::State::Unreadable;
  return hash.IsVanilla() ? RioGameHashCache::State::Original : RioGameHashCache::State::Modified;
}

static bool ParseDigest(const std::string& hex, Common::SHA1::Digest* digest)
{
  if (hex.size() != digest->size() * 2 ||
      hex.find_first_not_of("0123456789abcdefABCDEF") != std::string::npos)
  {
    return false;
  }
  for (size_t i = 0; i < digest->size(); ++i)
    (*digest)[i] = static_cast<u8>(std::stoul(hex.substr(i * 2, 2), nullptr, 16));
  return true;
}

RioGameHashCache::RioGameHashCache(std::string cache_path, ResultCallback callback,
                                   HashFunction hash_function,
                                   std::chrono::milliseconds unreadable_retry_delay)
    : m_cache_path(std::move(cache_path)), m_callback(std::move(callback)),
      m_hash_function(std::move(hash_function)), m_unreadable_retry_delay(unreadable_retry_delay)
{
  Load();
  m_thread = std::thread(&RioGameHashCache::ThreadLoop, this);
}

RioGameHashCache::~RioGameHashCache()
{
  {
    std::lock_guard lk(m_mutex);
    m_shutdown = true;
    m_stop_current = true;
  }
  m_condition.notify_all();
  m_thread.join();
}

void RioGameHashCache::Request(const std::string& path)
{
  {
    std::lock_guard lk(m_mutex);
    Forget(path);
    m_to_look_up.push_back(path);
  }
  m_condition.notify_all();
}

void RioGameHashCache::Remove(const std::string& path)
{
  std::lock_guard lk(m_mutex);
  Forget(path);
}

void RioGameHashCache::Clear()
{
  std::lock_guard lk(m_mutex);
  m_to_look_up.clear();
  m_to_hash.clear();
  m_states.clear();
  m_retries.clear();
  m_saved.clear();
  m_discard_current = true;
  m_stop_current = true;
  File::Delete(m_cache_path, File::IfAbsentBehavior::NoConsoleWarning);
}

void RioGameHashCache::SetPaused(bool paused)
{
  {
    std::lock_guard lk(m_mutex);
    m_paused = paused;
    if (paused)
      m_stop_current = true;
  }
  m_condition.notify_all();
}

RioGameHashCache::State RioGameHashCache::GetState(const std::string& path) const
{
  std::lock_guard lk(m_mutex);
  const auto it = m_states.find(path);
  return it == m_states.end() ? State::Unknown : it->second;
}

std::optional<DiscIO::RioGameHash> RioGameHashCache::GetSavedHash(const std::string& path) const
{
  const std::optional<FileStamp> stamp = GetFileStamp(path);
  if (!stamp)
    return std::nullopt;

  std::lock_guard lk(m_mutex);
  const auto it = m_saved.find(path);
  if (it == m_saved.end() || it->second.stamp != *stamp)
    return std::nullopt;
  return it->second.hash;
}

void RioGameHashCache::Store(const std::string& path, const std::optional<FileStamp>& stamp,
                             const DiscIO::RioGameHash& hash)
{
  if (hash.status != DiscIO::RioGameHash::HashStatus::Complete || !stamp ||
      GetFileStamp(path) != stamp)
  {
    return;
  }

  {
    std::lock_guard lk(m_mutex);
    Forget(path);
    m_states[path] = GetHashState(hash);
    m_saved[path] = {*stamp, hash};
    Save();
  }
  m_callback(path);
}

std::optional<RioGameHashCache::FileStamp> RioGameHashCache::GetFileStamp(const std::string& path)
{
  namespace fs = std::filesystem;

  const fs::path file = StringToPath(path);
  std::error_code error;
  FileStamp stamp;

  const auto add = [&](const fs::path& entry, bool is_directory) {
    if (!is_directory)
    {
      const auto size = fs::file_size(entry, error);
      if (error)
        return false;
      stamp.size += size;
    }
    const auto time = fs::last_write_time(entry, error);
    if (error)
      return false;
    stamp.modified_time =
        std::max(stamp.modified_time, static_cast<s64>(time.time_since_epoch().count()));
    return true;
  };

  stamp.modified_time = std::numeric_limits<s64>::min();
  if (!add(file, false))
    return std::nullopt;

  // An extracted folder is in the games list as sys/main.dol, with the rest of the game around it
  const fs::path sys = file.parent_path();
  const fs::path files = sys.parent_path() / "files";
  if (file.filename() != "main.dol" || sys.filename() != "sys" || !fs::is_directory(files, error))
    return stamp;

  stamp.size = 0;
  for (const fs::path& directory : {sys, files})
  {
    // A directory's time changes when a file in it is added, removed or renamed
    if (!add(directory, true))
      return std::nullopt;
    fs::recursive_directory_iterator it(directory, error);
    for (; !error && it != fs::recursive_directory_iterator(); it.increment(error))
    {
      const bool is_directory = it->is_directory(error);
      if (error || !add(it->path(), is_directory))
        return std::nullopt;
    }
    if (error)
      return std::nullopt;
  }
  return stamp;
}

DiscIO::RioGameHash RioGameHashCache::HashGame(const std::string& path,
                                               const DiscIO::RioGameHashProgress& progress)
{
  const std::unique_ptr<DiscIO::Volume> volume = DiscIO::CreateVolume(path);
  return volume ? DiscIO::CalculateRioGameHash(*volume, progress) : DiscIO::RioGameHash{};
}

bool RioGameHashCache::WaitForWork(std::unique_lock<std::mutex>& lk)
{
  const auto has_work = [this] {
    return m_shutdown || !m_to_look_up.empty() || (!m_paused && !m_to_hash.empty());
  };

  while (true)
  {
    std::optional<std::chrono::steady_clock::time_point> next_retry;
    for (auto& [path, retry] : m_retries)
    {
      if (retry.time && *retry.time <= std::chrono::steady_clock::now())
      {
        retry.time.reset();
        m_to_look_up.push_back(path);
      }
      else if (retry.time && (!next_retry || *retry.time < *next_retry))
      {
        next_retry = retry.time;
      }
    }

    // Only this thread adds retries, so there won't be an earlier one while it waits
    if (!next_retry)
      m_condition.wait(lk, has_work);
    else if (!m_condition.wait_until(lk, *next_retry, has_work))
      continue;
    return !m_shutdown;
  }
}

bool RioGameHashCache::SetState(const std::string& path, State state)
{
  if (state != State::Unreadable)
    m_retries.erase(path);
  const auto [it, is_new] = m_states.try_emplace(path, state);
  return is_new || std::exchange(it->second, state) != state;
}

void RioGameHashCache::RetryLater(const std::string& path)
{
  Retry& retry = m_retries[path];
  if (retry.attempts < MAX_UNREADABLE_RETRIES)
  {
    retry.time =
        std::chrono::steady_clock::now() + m_unreadable_retry_delay * (1 << retry.attempts);
    ++retry.attempts;
  }
}

void RioGameHashCache::ThreadLoop()
{
  Common::SetCurrentThreadName("Rio Game Hash");

  std::unique_lock lk(m_mutex);
  while (true)
  {
    if (!WaitForWork(lk))
      return;

    // Look everything up first, so that one slow copy doesn't hold up the ones that are saved
    const bool look_up = !m_to_look_up.empty();
    std::deque<std::string>& queue = look_up ? m_to_look_up : m_to_hash;
    const std::string path = std::move(queue.front());
    queue.pop_front();
    m_current = path;
    m_discard_current = false;
    m_stop_current = false;

    lk.unlock();
    const std::optional<FileStamp> stamp = GetFileStamp(path);
    lk.lock();

    bool has_result = false;
    bool file_changed = false;

    if (m_discard_current)
    {
      // Removed or requested again
    }
    else if (!stamp)
    {
      // The file is gone or can't be read
      has_result = SetState(path, State::Unreadable);
      RetryLater(path);
    }
    else if (look_up)
    {
      const auto it = m_saved.find(path);
      if (it != m_saved.end() && it->second.stamp == *stamp)
      {
        has_result = SetState(path, GetHashState(it->second.hash));
      }
      else
      {
        m_to_hash.push_back(path);
      }
    }
    else
    {
      lk.unlock();
      const DiscIO::RioGameHash hash =
          m_hash_function(path, [this](u64, u64) { return !m_stop_current; });
      file_changed = GetFileStamp(path) != stamp;
      lk.lock();

      if (m_discard_current)
      {
        file_changed = false;
      }
      else if (hash.status == DiscIO::RioGameHash::HashStatus::Cancelled)
      {
        m_to_hash.push_front(path);
        file_changed = false;
      }
      else if (file_changed)
      {
        // Something is still writing to it, so go through the others first
        m_to_hash.push_back(path);
      }
      else
      {
        has_result = SetState(path, GetHashState(hash));
        // A copy that can't be read may only be in use by another program, so don't save that
        if (hash.status == DiscIO::RioGameHash::HashStatus::Complete)
        {
          m_saved[path] = {*stamp, hash};
          Save();
        }
        else
        {
          RetryLater(path);
        }
      }
    }

    m_current.clear();

    if (has_result)
    {
      lk.unlock();
      m_callback(path);
      lk.lock();
    }
    else if (file_changed)
    {
      m_condition.wait_for(lk, RETRY_DELAY, [this] { return m_shutdown || !m_to_look_up.empty(); });
    }
  }
}

void RioGameHashCache::Forget(const std::string& path)
{
  std::erase(m_to_look_up, path);
  std::erase(m_to_hash, path);
  m_states.erase(path);
  m_retries.erase(path);
  if (m_current == path)
  {
    m_discard_current = true;
    m_stop_current = true;
  }
}

// One line for each copy: size, modified time, game hash, code hash, path
void RioGameHashCache::Load()
{
  std::string contents;
  if (!File::Exists(m_cache_path) || !File::ReadFileToString(m_cache_path, contents))
    return;

  std::istringstream stream(contents);
  std::string line;
  if (!std::getline(stream, line) || StripWhitespace(line) != CACHE_HEADER)
    return;

  while (std::getline(stream, line))
  {
    if (line.ends_with('\r'))
      line.pop_back();

    std::istringstream fields(line);
    SavedHash saved;
    std::string game_hash, code_hash, path;
    fields >> saved.stamp.size >> saved.stamp.modified_time >> game_hash >> code_hash;
    if (!fields || fields.get() != ' ' || !std::getline(fields, path) ||
        !ParseDigest(game_hash, &saved.hash.game_hash) ||
        !ParseDigest(code_hash, &saved.hash.code_hash))
    {
      continue;
    }
    saved.hash.status = DiscIO::RioGameHash::HashStatus::Complete;
    m_saved[path] = saved;
  }
}

void RioGameHashCache::Save() const
{
  std::string contents = fmt::format("{}\n", CACHE_HEADER);
  for (const auto& [path, saved] : m_saved)
  {
    if (path.find_first_of("\r\n") != std::string::npos)
      continue;
    contents += fmt::format("{} {} {} {} {}\n", saved.stamp.size, saved.stamp.modified_time,
                            Common::BytesToHexString(saved.hash.game_hash),
                            Common::BytesToHexString(saved.hash.code_hash), path);
  }

  if (!File::CreateFullPath(m_cache_path) || !File::WriteStringToFile(m_cache_path, contents))
    WARN_LOG_FMT(COMMON, "Failed to save {}", m_cache_path);
}

NetPlay::SyncIdentifierComparison
CompareRioGameHash(const Common::SHA1::Digest& host_hash, RioGameHashCache::State state,
                   const std::optional<DiscIO::RioGameHash>& saved_hash)
{
  using State = RioGameHashCache::State;

  if (state == State::Unknown)
    return NetPlay::SyncIdentifierComparison::Unknown;

  if (state == State::Unreadable)
    return NetPlay::SyncIdentifierComparison::DifferentGame;

  if (saved_hash)
  {
    return saved_hash->game_hash == host_hash ? NetPlay::SyncIdentifierComparison::SameGame :
                                                NetPlay::SyncIdentifierComparison::DifferentHash;
  }

  // An original copy without a saved hash has just changed. A modified one is a
  // Riivolution mod.
  return state == State::Original ? NetPlay::SyncIdentifierComparison::Unknown :
                                    NetPlay::SyncIdentifierComparison::DifferentHash;
}

LobbyCopyChoice ChooseLobbyCopy(std::span<const LobbyCopy> copies, bool allow_different_copy)
{
  using Comparison = NetPlay::SyncIdentifierComparison;

  LobbyCopyChoice choice;
  bool is_checking = false;
  for (size_t i = 0; i < copies.size(); ++i)
  {
    const Comparison comparison = copies[i].comparison;
    if (comparison == Comparison::SameGame)
      return {comparison, i};

    choice.status = std::min(choice.status, comparison);
    is_checking |= comparison == Comparison::Unknown;
    if (allow_different_copy &&
        (comparison == Comparison::DifferentHash || comparison == Comparison::Unknown) &&
        (!choice.index || (copies[i].state == RioGameHashCache::State::Original &&
                           copies[*choice.index].state != RioGameHashCache::State::Original)))
    {
      choice.index = i;
    }
  }

  // The copy that's being checked might be the right one
  if (is_checking)
    choice.status = Comparison::Unknown;
  return choice;
}
}  // namespace UICommon
