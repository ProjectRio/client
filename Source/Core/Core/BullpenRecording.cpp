// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/BullpenRecording.h"

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstring>
#include <memory>
#include <set>

#include <fmt/format.h>
#include <zstd.h>

#include "Common/FileUtil.h"
#include "Common/IOFile.h"
#include "Common/ScopeGuard.h"
#include "Core/Bullpen.h"
#include "Core/Core.h"
#include "Core/GeckoCodeConfig.h"
#include "Core/HW/Memmap.h"
#include "Core/MSB_StatTracker.h"
#include "Core/PowerPC/MMU.h"
#include "Core/PowerPC/PowerPC.h"
#include "Core/System.h"

namespace Bullpen
{
namespace
{
// The file: the header, the regions (address and size), then one zstd stream of frames. Each frame
// is its number, its flags and the words that changed since the frame before, as runs of a first
// word, a count and that many words, ending with a count of 0. Integers are little endian; the
// words are as the game has them. The memory before the first frame is all zero.
struct Header
{
  char magic[4] = {'B', 'P', 'T', 'R'};
  u32 version = 1;
  u32 region_count = 0;
};

constexpr u8 FLAG_LOADING_FROM_HUD = 1;
constexpr int COMPRESSION_LEVEL = 12;
constexpr size_t FLUSH_SIZE = 1 << 20;

u32 TotalWords(const std::vector<MemoryRegion>& regions)
{
  u32 words = 0;
  for (const MemoryRegion& r : regions)
    words += r.size / 4;
  return words;
}

bool AreValid(const std::vector<MemoryRegion>& regions)
{
  return !regions.empty() && std::ranges::all_of(regions, [](const MemoryRegion& r) {
    return r.address % 4 == 0 && r.size % 4 == 0 && r.size != 0 && r.address >= 0x80000000 &&
           u64{r.address} + r.size <= 0x80000000 + u64{Memory::MEM1_SIZE_RETAIL};
  });
}

template <typename T>
void Append(std::vector<u8>& out, T value)
{
  const auto* bytes = reinterpret_cast<const u8*>(&value);
  out.insert(out.end(), bytes, bytes + sizeof(T));
}

struct Recording
{
  File::IOFile file;
  std::vector<MemoryRegion> regions;
  std::vector<u32> image;  // the regions as they were on the last frame
  std::vector<u32> now;
  std::vector<u8> pending;
  std::vector<u8> compressed;
  std::unique_ptr<ZSTD_CStream, decltype(&ZSTD_freeCStream)> stream{ZSTD_createCStream(),
                                                                    ZSTD_freeCStream};
  u64 frames = 0;
  bool failed = false;

  void Compress(ZSTD_EndDirective mode)
  {
    ZSTD_inBuffer in{pending.data(), pending.size(), 0};
    size_t left;
    do
    {
      ZSTD_outBuffer out{compressed.data(), compressed.size(), 0};
      left = ZSTD_compressStream2(stream.get(), &out, &in, mode);
      if (ZSTD_isError(left) || !file.WriteBytes(compressed.data(), out.pos))
      {
        failed = true;
        break;
      }
    } while (mode == ZSTD_e_end ? left != 0 : in.pos != in.size);
    pending.clear();
  }
};

std::unique_ptr<Recording> s_recording;  // CPU thread, or holding a guard

// Which addresses the tracker read that no region covers. Only used while the tracker runs
std::vector<MemoryRegion> s_known_regions;
std::set<u32> s_unknown_reads;

void OnTrackerRead(u32 address, u32 size)
{
  for (const MemoryRegion& r : s_known_regions)
  {
    if (address >= r.address && address + size <= r.address + r.size)
      return;
  }
  s_unknown_reads.insert(address);
}

std::string DescribeUnknownReads()
{
  std::string out = "the stat tracker read memory the recording doesn't have:";
  size_t n = 0;
  for (const u32 address : s_unknown_reads)
  {
    if (++n > 12)
      return out + fmt::format(" and {} more", s_unknown_reads.size() - 12);
    out += fmt::format(" 0x{:08X}", address);
  }
  return out;
}

template <typename T>
bool Take(const std::vector<u8>& data, size_t* pos, T* value)
{
  if (data.size() - *pos < sizeof(T))
    return false;
  std::memcpy(value, data.data() + *pos, sizeof(T));
  *pos += sizeof(T);
  return true;
}

bool ReadRecording(const std::string& path, std::vector<MemoryRegion>* regions,
                   std::vector<u8>* frames)
{
  std::string raw;
  Header header;
  if (!File::ReadFileToString(path, raw) || raw.size() < sizeof(header))
    return false;
  std::memcpy(&header, raw.data(), sizeof(header));
  const size_t start = sizeof(header) + size_t{header.region_count} * sizeof(MemoryRegion);
  if (std::memcmp(header.magic, Header{}.magic, 4) != 0 || header.version != Header{}.version ||
      header.region_count > 4096 || raw.size() < start)
  {
    return false;
  }
  regions->resize(header.region_count);
  std::memcpy(regions->data(), raw.data() + sizeof(header), start - sizeof(header));
  if (!AreValid(*regions))
    return false;

  const std::unique_ptr<ZSTD_DStream, decltype(&ZSTD_freeDStream)> stream{ZSTD_createDStream(),
                                                                          ZSTD_freeDStream};
  ZSTD_inBuffer in{raw.data() + start, raw.size() - start, 0};
  std::vector<u8> buffer(ZSTD_DStreamOutSize());
  size_t left = 1;
  while (left != 0)
  {
    ZSTD_outBuffer out{buffer.data(), buffer.size(), 0};
    left = ZSTD_decompressStream(stream.get(), &out, &in);
    if (ZSTD_isError(left) || (left != 0 && out.pos == 0 && in.pos == in.size))
      return false;
    frames->insert(frames->end(), buffer.begin(), buffer.begin() + out.pos);
  }
  return true;
}
}  // namespace

bool StartRecording(const std::string& path, std::vector<MemoryRegion> regions)
{
  if (!AreValid(regions))
    return false;
  auto rec = std::make_unique<Recording>();
  Header header;
  header.region_count = static_cast<u32>(regions.size());
  if (!rec->file.Open(path, "wb") || !rec->file.WriteArray(&header, 1) ||
      !rec->file.WriteArray(regions.data(), regions.size()))
  {
    return false;
  }
  rec->regions = std::move(regions);
  rec->image.assign(TotalWords(rec->regions), 0);
  rec->now.resize(rec->image.size());
  rec->compressed.resize(ZSTD_CStreamOutSize());
  ZSTD_CCtx_setParameter(rec->stream.get(), ZSTD_c_compressionLevel, COMPRESSION_LEVEL);
  s_known_regions = rec->regions;
  s_unknown_reads.clear();
  s_recording = std::move(rec);
  return true;
}

u64 StopRecording(std::string* error)
{
  if (!s_recording)
  {
    *error = "nothing is being recorded";
    return 0;
  }
  s_recording->Compress(ZSTD_e_end);
  const u64 frames = s_recording->frames;
  if (s_recording->failed || !s_recording->file.Close())
    *error = "the recording couldn't be written";
  else if (!s_unknown_reads.empty())
    *error = DescribeUnknownReads();
  s_recording.reset();
  return frames;
}

void BeforeTracker(const Core::CPUThreadGuard& guard)
{
  if (!s_recording)
    return;
  Recording& rec = *s_recording;
  const auto& memory = guard.GetSystem().GetMemory();
  u32 word = 0;
  for (const MemoryRegion& r : rec.regions)
  {
    memory.CopyFromEmu(&rec.now[word], r.address & 0x3FFFFFFF, r.size);
    word += r.size / 4;
  }

  Append(rec.pending, static_cast<u32>(CurrentFrame()));
  Append(rec.pending, static_cast<u8>(Gecko::isLoadingFromHUD ? FLAG_LOADING_FROM_HUD : 0));
  const u32 words = static_cast<u32>(rec.now.size());
  for (u32 i = 0; i < words;)
  {
    if (rec.now[i] == rec.image[i])
    {
      ++i;
      continue;
    }
    u32 end = i + 1;
    while (end < words && end - i < 0xFFFF && rec.now[end] != rec.image[end])
      ++end;
    Append(rec.pending, static_cast<u16>(end - i));
    Append(rec.pending, i);
    const auto* bytes = reinterpret_cast<const u8*>(&rec.now[i]);
    rec.pending.insert(rec.pending.end(), bytes, bytes + (end - i) * 4);
    i = end;
  }
  Append(rec.pending, u16{0});
  std::swap(rec.image, rec.now);
  ++rec.frames;
  if (rec.pending.size() >= FLUSH_SIZE)
    rec.Compress(ZSTD_e_continue);

  PowerPC::MMU::SetHostReadObserver(OnTrackerRead);
}

void AfterTracker()
{
  if (s_recording)
    PowerPC::MMU::SetHostReadObserver(nullptr);
}

int Replay(const ReplayOptions& options)
{
  std::vector<MemoryRegion> regions;
  std::vector<u8> frames;
  if (!ReadRecording(options.recording, &regions, &frames))
  {
    fprintf(stderr, "Bullpen: can't read the recording %s\n", options.recording.c_str());
    return 1;
  }
  if (!PrepareOutputs(options.hud_path, options.capture_dir))
    return 1;
  Common::ScopeGuard capture_guard([] { FinishOutputs(); });

  // Just enough of the console for the tracker to read memory: MEM1, mapped at 0x80000000 as the
  // boot process does (CBoot::SetupMSR and SetupBAT)
  Core::DeclareAsCPUThread();
  auto& system = Core::System::GetInstance();
  auto& memory = system.GetMemory();
  auto& ppc_state = system.GetPPCState();
  memory.Init();
  ppc_state.msr.DR = 1;
  ppc_state.msr.IR = 1;
  PowerPC::MSRUpdated(ppc_state);
  ppc_state.spr[SPR_DBAT0U] = 0x80001fff;
  ppc_state.spr[SPR_DBAT0L] = 0x00000002;
  system.GetMMU().DBATUpdated();
  Common::ScopeGuard memory_guard([&] {
    PowerPC::MMU::SetHostReadObserver(nullptr);
    memory.Shutdown();
    Core::UndeclareAsCPUThread();
  });

  // Where each word of the recording goes
  std::vector<u8*> words;
  words.reserve(TotalWords(regions));
  for (const MemoryRegion& r : regions)
  {
    for (u32 offset = 0; offset < r.size; offset += 4)
      words.push_back(memory.GetRAM() + (r.address & 0x3FFFFFFF) + offset);
  }

  s_known_regions = regions;
  s_unknown_reads.clear();
  PowerPC::MMU::SetHostReadObserver(OnTrackerRead);

  const auto tracker = std::make_unique<StatTracker>();
  tracker->init();
  u64 count = 0;
  size_t pos = 0;
  while (pos < frames.size())
  {
    u32 frame;
    u8 flags;
    if (!Take(frames, &pos, &frame) || !Take(frames, &pos, &flags))
      break;
    for (;;)
    {
      u16 run;
      u32 first;
      if (!Take(frames, &pos, &run))
        return 1;
      if (run == 0)
        break;
      if (!Take(frames, &pos, &first) || frames.size() - pos < size_t{run} * 4 ||
          size_t{first} + run > words.size())
      {
        fprintf(stderr, "Bullpen: the recording is damaged at frame %u\n", frame);
        return 1;
      }
      for (u32 i = 0; i < run; ++i, pos += 4)
        std::memcpy(words[first + i], frames.data() + pos, 4);
    }
    SetCurrentFrame(frame);
    Gecko::isLoadingFromHUD = (flags & FLAG_LOADING_FROM_HUD) != 0;
    tracker->Run(Core::CPUThreadGuard(system));
    ++count;
  }

  fprintf(stderr, "Bullpen: replayed %llu frames\n", static_cast<unsigned long long>(count));
  if (!s_unknown_reads.empty())
  {
    fprintf(stderr, "Bullpen: %s\n", DescribeUnknownReads().c_str());
    return 2;
  }
  return 0;
}
}  // namespace Bullpen
