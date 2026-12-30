// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DiscIO/RioGameHash.h"

#include <algorithm>
#include <chrono>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "Common/CommonTypes.h"
#include "Common/Crypto/SHA1.h"
#include "Common/Logging/Log.h"

#include "DiscIO/DiscUtils.h"
#include "DiscIO/Filesystem.h"
#include "DiscIO/Volume.h"

namespace DiscIO
{
// Mario Superstar Baseball (USA), GYQE01 revision 0. This has to be generated again if
// CalculateRioGameHash or VolumeGC::GetSyncHash changes what it hashes, or every copy will count as
// modified. RioGameHashTest.HashIsStable fails when that happens. To generate it, run
// "dolphin-tool header --game_hash" on a disc image that "dolphin-tool verify" reports as good.
static constexpr Common::SHA1::Digest VANILLA_GAME_HASH{0x71, 0x44, 0x5b, 0x8b, 0x88, 0x35, 0xf9,
                                                        0x26, 0x9d, 0x63, 0x55, 0x89, 0x22, 0xf7,
                                                        0x45, 0xb8, 0x46, 0x63, 0xde, 0x77};

static constexpr u64 CHUNK_SIZE = 0x400000;

namespace
{
struct FileToHash
{
  u64 offset;
  u64 size;
  bool is_code;
};
}  // namespace

static void AddFiles(const FileInfo& directory, std::vector<FileToHash>* files)
{
  for (const FileInfo& file_info : directory)
  {
    if (file_info.IsDirectory())
    {
      AddFiles(file_info, files);
    }
    else
    {
      const bool is_code = directory.IsRoot() && file_info.NameCaseInsensitiveEquals("aaaa.dat");
      files->push_back({file_info.GetOffset(), file_info.GetSize(), is_code});
    }
  }
}

bool IsMarioSuperstarBaseball(std::string_view game_id)
{
  return game_id == "GYQE01";
}

bool RioGameHash::IsVanilla() const
{
  return status == HashStatus::Complete && game_hash == VANILLA_GAME_HASH;
}

RioGameHash CalculateRioGameHash(const Volume& volume, const RioGameHashProgress& progress)
{
  const auto start = std::chrono::steady_clock::now();
  const Partition partition = volume.GetGamePartition();

  const std::optional<u64> dol_offset = GetBootDOLOffset(volume, partition);
  if (!dol_offset)
    return {};
  const std::optional<u32> dol_size = GetBootDOLSize(volume, partition, *dol_offset);
  if (!dol_size)
    return {};

  const FileSystem* file_system = volume.GetFileSystem(partition);
  if (!file_system || !file_system->IsValid())
    return {};

  std::vector<FileToHash> files;
  AddFiles(file_system->GetRoot(), &files);

  if (std::none_of(files.begin(), files.end(), [](const FileToHash& f) { return f.is_code; }))
    return {};

  u64 bytes_total = *dol_size;
  for (const FileToHash& file : files)
    bytes_total += file.size;

  auto game_context = Common::SHA1::CreateContext();
  auto code_context = Common::SHA1::CreateContext();

  // The disc header, apploader and main.dol, and every file's path and size
  const Common::SHA1::Digest sync_hash = volume.GetSyncHash();
  game_context->Update(sync_hash.data(), sync_hash.size());

  std::vector<u8> buffer(CHUNK_SIZE);
  u64 bytes_done = 0;

  const auto hash_range = [&](u64 offset, u64 size, bool is_game, bool is_code) {
    while (size > 0)
    {
      if (progress && !progress(bytes_done, bytes_total))
        return RioGameHash::HashStatus::Cancelled;

      const u64 length = std::min(size, CHUNK_SIZE);
      if (!volume.Read(offset, length, buffer.data(), partition))
        return RioGameHash::HashStatus::Unreadable;

      if (is_game)
        game_context->Update(buffer.data(), length);
      if (is_code)
        code_context->Update(buffer.data(), length);

      offset += length;
      size -= length;
      bytes_done += length;
    }
    return RioGameHash::HashStatus::Complete;
  };

  RioGameHash result;

  // main.dol is already in the game hash, through the sync hash
  result.status = hash_range(*dol_offset, *dol_size, false, true);
  if (result.status != RioGameHash::HashStatus::Complete)
    return result;

  for (const FileToHash& file : files)
  {
    result.status = hash_range(file.offset, file.size, true, file.is_code);
    if (result.status != RioGameHash::HashStatus::Complete)
      return result;
  }

  if (progress)
    progress(bytes_done, bytes_total);

  result.game_hash = game_context->Finish();
  result.code_hash = code_context->Finish();

  const std::chrono::duration<double> elapsed = std::chrono::steady_clock::now() - start;
  NOTICE_LOG_FMT(DISCIO, "Hashed {} bytes of the game in {:.2f} s. Original copy: {}", bytes_done,
                 elapsed.count(), result.IsVanilla());
  return result;
}
}  // namespace DiscIO
