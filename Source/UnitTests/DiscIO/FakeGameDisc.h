// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <cstring>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "Common/CommonTypes.h"
#include "Common/Swap.h"

#include "DiscIO/Blob.h"
#include "DiscIO/RioGameHash.h"

class MemoryBlobReader final : public DiscIO::BlobReader
{
public:
  explicit MemoryBlobReader(std::vector<u8> data) : m_data(std::move(data)) {}

  DiscIO::BlobType GetBlobType() const override { return DiscIO::BlobType::PLAIN; }
  std::unique_ptr<BlobReader> CopyReader() const override
  {
    return std::make_unique<MemoryBlobReader>(m_data);
  }
  u64 GetRawSize() const override { return m_data.size(); }
  u64 GetDataSize() const override { return m_data.size(); }
  DiscIO::DataSizeType GetDataSizeType() const override { return DiscIO::DataSizeType::Accurate; }
  u64 GetBlockSize() const override { return 0; }
  bool HasFastRandomAccessInBlock() const override { return true; }
  std::string GetCompressionMethod() const override { return {}; }
  std::optional<int> GetCompressionLevel() const override { return std::nullopt; }

  bool Read(u64 offset, u64 size, u8* out_ptr) override
  {
    if (offset > m_data.size() || size > m_data.size() - offset)
      return false;
    std::memcpy(out_ptr, m_data.data() + offset, size);
    return true;
  }

private:
  std::vector<u8> m_data;
};

// A tiny made-up disc: aaaa.dat, snd/music.adp and ZZZZ.dat
struct FakeDisc
{
  std::vector<u8> dol_code = std::vector<u8>(0x40, 0x11);
  std::vector<u8> aaaa = std::vector<u8>(0x123, 0x22);
  std::vector<u8> music = std::vector<u8>(0x80, 0x33);
  // Bigger than one read, and not a multiple of it
  std::vector<u8> zzzz = std::vector<u8>(0x400000 + 0x321, 0x44);
  std::string aaaa_name = "aaaa.dat";
  // Where main.dol goes. The files follow it, so this moves everything.
  u32 dol_offset = 0x3000;
  bool files_reversed = false;

  std::vector<u8> DOL() const
  {
    std::vector<u8> dol(0x100);
    Write32(&dol, 0x00, 0x100);
    Write32(&dol, 0x90, static_cast<u32>(dol_code.size()));
    dol.insert(dol.end(), dol_code.begin(), dol_code.end());
    return dol;
  }

  std::vector<u8> Build() const
  {
    std::vector<u8> disc(dol_offset);
    std::memcpy(disc.data(), "GYQE01", 6);
    Write32(&disc, 0x1c, 0xC2339F3D);
    // The apploader's code size
    Write32(&disc, 0x2440 + 0x14, 0x20);

    const auto append = [&disc](const std::vector<u8>& data) {
      disc.resize((disc.size() + 0x1f) & ~size_t(0x1f));
      const u32 offset = static_cast<u32>(disc.size());
      disc.insert(disc.end(), data.begin(), data.end());
      return offset;
    };

    Write32(&disc, 0x420, append(DOL()));

    u32 aaaa_offset, music_offset, zzzz_offset;
    if (files_reversed)
    {
      zzzz_offset = append(zzzz);
      music_offset = append(music);
      aaaa_offset = append(aaaa);
    }
    else
    {
      aaaa_offset = append(aaaa);
      music_offset = append(music);
      zzzz_offset = append(zzzz);
    }

    std::string names;
    std::vector<u8> fst;
    const auto add_entry = [&](bool directory, std::string_view name, u32 offset, u32 size) {
      const size_t entry = fst.size();
      fst.resize(entry + 0xc);
      Write32(&fst, entry, (directory ? 0x01000000 : 0) | static_cast<u32>(names.size()));
      Write32(&fst, entry + 4, offset);
      Write32(&fst, entry + 8, size);
      names.append(name).push_back('\0');
    };
    add_entry(true, "", 0, 5);
    add_entry(false, aaaa_name, aaaa_offset, static_cast<u32>(aaaa.size()));
    add_entry(true, "snd", 0, 4);
    add_entry(false, "music.adp", music_offset, static_cast<u32>(music.size()));
    add_entry(false, "ZZZZ.dat", zzzz_offset, static_cast<u32>(zzzz.size()));
    fst.insert(fst.end(), names.begin(), names.end());

    Write32(&disc, 0x424, append(fst));
    Write32(&disc, 0x428, static_cast<u32>(fst.size()));
    Write32(&disc, 0x42c, static_cast<u32>(fst.size()));
    return disc;
  }

  static void Write32(std::vector<u8>* data, size_t offset, u32 value)
  {
    const u32 swapped = Common::swap32(value);
    std::memcpy(data->data() + offset, &swapped, sizeof(swapped));
  }
};

// The hashes of the original game, so that a made-up disc can stand in for it. This is a separate
// copy from the one in RioGameHash.cpp, so that the tests notice if that one changes.
inline DiscIO::RioGameHash OriginalRioGameHash()
{
  DiscIO::RioGameHash hash;
  hash.status = DiscIO::RioGameHash::HashStatus::Complete;
  hash.game_hash = {0x71, 0x44, 0x5b, 0x8b, 0x88, 0x35, 0xf9, 0x26, 0x9d, 0x63,
                    0x55, 0x89, 0x22, 0xf7, 0x45, 0xb8, 0x46, 0x63, 0xde, 0x77};
  hash.code_hash = {0x9e, 0x23, 0x65, 0xa5, 0x4b, 0x77, 0x49, 0x3c, 0x9a, 0x10,
                    0xa5, 0x90, 0x63, 0xe5, 0x2f, 0x33, 0x2f, 0x1b, 0x4f, 0xe7};
  return hash;
}
