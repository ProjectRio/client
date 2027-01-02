// Copyright 2010 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/GeckoCode.h"

#include <algorithm>
#include <iterator>
#include <mutex>
#include <optional>
#include <string>
#include <tuple>
#include <vector>

#include "Common/ChunkFile.h"
#include "Common/CommonPaths.h"
#include "Common/CommonTypes.h"
#include "Common/FileUtil.h"

#include "Core/AchievementManager.h"
#include "Core/Config/MainSettings.h"
#include "Core/Core.h"
#include "Core/GeckoCodeConfig.h"
#include "Core/Host.h"
#include "Core/PowerPC/MMU.h"
#include "Core/PowerPC/PowerPC.h"
#include "Core/RioFunctions.h"
#include "Core/System.h"

namespace Gecko
{
static constexpr u32 CODE_SIZE = 8;

bool operator==(const GeckoCode& lhs, const GeckoCode& rhs)
{
  return lhs.codes == rhs.codes;
}

bool operator==(const GeckoCode::Code& lhs, const GeckoCode::Code& rhs)
{
  return std::tie(lhs.address, lhs.data) == std::tie(rhs.address, rhs.data);
}

enum class Installation
{
  Uninstalled,
  Installed,
  Failed
};

static Installation s_code_handler_installed = Installation::Uninstalled;
// the currently active codes
static std::vector<GeckoCode> s_active_codes;
static std::vector<GeckoCode> s_synced_codes;
// Which of Rio Web's code versions the active codes include
static std::vector<int> s_active_version_ids;
static std::mutex s_active_codes_lock;

size_t CountEnabledCodes()
{
  // Project Rio: only count the codes the player turned on. Those run even with cheats disabled
  // (see RunCodeHandler), but not while a tag set is active.
  if (Core::isTagSetActive())
    return 0;

  std::lock_guard guard(s_active_codes_lock);
  return std::ranges::count(s_active_codes, false, &GeckoCode::built_in_code);
}

void SetActiveCodes(std::span<const GeckoCode> gcodes, const std::string& game_id, u16 revision)
{
  std::lock_guard lk(s_active_codes_lock);

  s_active_codes.clear();

  // Project Rio: the built-in codes always run, whether or not cheats are enabled. While a tag set
  // is active, they and the tag set's own codes are the only ones that run.
  std::optional<std::vector<std::string>> tagset_gecko_string = Core::GetTagSetGeckoString();
  s_active_version_ids = Core::GetTagSetGeckoVersionIds();

  const auto should_be_activated = [&game_id, &revision](const GeckoCode& code) {
    return AchievementManager::GetInstance().ShouldGeckoCodeBeActivated(code, game_id, revision);
  };

  if (Core::isTagSetActive() == false)
  {
    s_active_codes.reserve(gcodes.size());
    std::copy_if(gcodes.begin(), gcodes.end(), std::back_inserter(s_active_codes),
                 [&](const GeckoCode& code) {
                   return code.built_in_code || should_be_activated(code);
                 });
  }
  else
  {
    s_active_codes.reserve(gcodes.size());
    std::copy_if(gcodes.begin(), gcodes.end(), std::back_inserter(s_active_codes),
                 [](const GeckoCode& code) { return code.built_in_code; });

    if (tagset_gecko_string.has_value())
    {
      GeckoCode gcode;
      for (auto& line : tagset_gecko_string.value())
      {
        GeckoCode::Code new_code;
        // TODO: support options
        if (std::optional<GeckoCode::Code> code = DeserializeLine(line))
          new_code = *code;
        else
          new_code.original_line = line;
        gcode.codes.push_back(new_code);
      }
      s_active_codes.push_back(gcode);
    }
  }

  s_active_codes.shrink_to_fit();

  s_code_handler_installed = Installation::Uninstalled;
}

std::vector<int> GetLoadedVersionIds()
{
  std::lock_guard lk(s_active_codes_lock);
  // If the list didn't fit in the game's memory, none of it is running
  return s_code_handler_installed == Installation::Failed ? std::vector<int>{} : s_active_version_ids;
}

void SetSyncedCodesAsActive()
{
  s_active_codes.clear();
  s_active_codes.reserve(s_synced_codes.size());
  s_active_codes = s_synced_codes;
}

void UpdateSyncedCodes(std::span<const GeckoCode> gcodes)
{
  s_synced_codes.clear();
  s_synced_codes.reserve(gcodes.size());
  std::copy_if(gcodes.begin(), gcodes.end(), std::back_inserter(s_synced_codes),
               [](const GeckoCode& code) { return code.enabled; });
  s_synced_codes.shrink_to_fit();
}

std::vector<GeckoCode> SetAndReturnActiveCodes(std::span<const GeckoCode> gcodes)
{
  std::lock_guard lk(s_active_codes_lock);

  s_active_codes.clear();

  // Project Rio: codes run whether or not cheats are enabled
  s_active_codes.reserve(gcodes.size());
  std::copy_if(gcodes.begin(), gcodes.end(), std::back_inserter(s_active_codes),
               [](const GeckoCode& code) { return code.enabled; });
  s_active_codes.shrink_to_fit();

  s_code_handler_installed = Installation::Uninstalled;

  return s_active_codes;
}

// Requires s_active_codes_lock
// NOTE: Refer to "codehandleronly.s" from Gecko OS.
static Installation InstallCodeHandlerLocked(const Core::CPUThreadGuard& guard)
{
  std::string data;
  if (!File::ReadFileToString(File::GetSysDirectory() + GECKO_CODE_HANDLER, data))
  {
    ERROR_LOG_FMT(ACTIONREPLAY,
                  "Could not enable cheats because " GECKO_CODE_HANDLER " was missing.");
    return Installation::Failed;
  }

  if (data.size() > INSTALLER_END_ADDRESS - INSTALLER_BASE_ADDRESS - CODE_SIZE)
  {
    ERROR_LOG_FMT(ACTIONREPLAY, GECKO_CODE_HANDLER " is too big. The file may be corrupt.");
    return Installation::Failed;
  }

  u8 mmio_addr = 0xCC;
  if (guard.GetSystem().IsWii())
  {
    mmio_addr = 0xCD;
  }

  // Install code handler
  for (u32 i = 0; i < data.size(); ++i)
    PowerPC::MMU::HostWrite<u8>(guard, data[i], INSTALLER_BASE_ADDRESS + i);

  // Patch the code handler to the current system type (Gamecube/Wii)
  for (u32 h = 0; h < data.length(); h += 4)
  {
    // Patch MMIO address
    if (PowerPC::MMU::HostRead<u32>(guard, INSTALLER_BASE_ADDRESS + h) ==
        (0x3f000000u | ((mmio_addr ^ 1) << 8)))
    {
      NOTICE_LOG_FMT(ACTIONREPLAY, "Patching MMIO access at {:08x}", INSTALLER_BASE_ADDRESS + h);
      PowerPC::MMU::HostWrite<u32>(guard, 0x3f000000u | mmio_addr << 8, INSTALLER_BASE_ADDRESS + h);
    }
  }

  // Project Rio: the code list goes at the top of memory instead of behind the code handler, which
  // only has room for a short list. Both netplay players must end up with the same placement.
  u32 codelist_base_address = INSTALLER_BASE_ADDRESS + static_cast<u32>(data.size()) - CODE_SIZE;
  u32 codelist_end_address = INSTALLER_END_ADDRESS;

  u32 gecko_end = PowerPC::MMU::HostRead<u32>(guard, 0x80000034);
  u32 total_bytes = 0;
  for (const GeckoCode& code : s_active_codes)
    total_bytes += static_cast<u32>(code.codes.size()) * CODE_SIZE;

  // A big list would overwrite the BI2 header the game reads at boot, so put it below BI2.
  // Smaller lists stay where they always were.
  // 0x10 padding is required. if you remove it the last code in the list won't be added. don't ask
  // questions
  constexpr u32 LIST_OVERHEAD = 0x10;
  constexpr u32 BI2_HEADER_SIZE = 0x28;
  const u32 list_bytes = total_bytes + LIST_OVERHEAD;
  const u32 bi2 = PowerPC::MMU::HostRead<u32>(guard, 0x800000F4);
  if (PowerPC::MMU::HostIsRAMAddress(guard, bi2) && bi2 < gecko_end &&
      gecko_end - bi2 < u64{list_bytes} + BI2_HEADER_SIZE)
  {
    NOTICE_LOG_FMT(ACTIONREPLAY,
                   "Codelist ({} bytes) would overwrite the BI2 header at {:08x}; placing it "
                   "below BI2",
                   total_bytes, bi2);
    gecko_end = bi2;
  }
  if (gecko_end < INSTALLER_END_ADDRESS || list_bytes > gecko_end - INSTALLER_END_ADDRESS)
  {
    ERROR_LOG_FMT(ACTIONREPLAY, "Could not enable cheats: the Gecko code list ({} bytes) does not "
                  "fit in memory below {:08x}.", total_bytes, gecko_end);
    return Installation::Failed;
  }
  if (total_bytes >= 0x100000)
  {
    WARN_LOG_FMT(ACTIONREPLAY, "The Gecko code list is very large ({} KiB) and uses game memory.",
                 total_bytes / 1024);
  }
  codelist_base_address = gecko_end - list_bytes;
  codelist_end_address = gecko_end;
  PowerPC::MMU::HostWrite<u32>(guard, codelist_base_address, 0x80000034);
  NOTICE_LOG_FMT(ACTIONREPLAY, "Codelist size: {:08x}", total_bytes);
  NOTICE_LOG_FMT(ACTIONREPLAY, "Codelist base: {:08x}", codelist_base_address);
  NOTICE_LOG_FMT(ACTIONREPLAY, "Codelist end:  {:08x}", codelist_end_address);

  // Point the code handler at the list (lis r15, ori r15)
  PowerPC::MMU::HostWrite<u32>(guard, ((codelist_base_address & 0xFFFF0000) >> 16) + 0x3DE00000,
                               0x80001904);
  PowerPC::MMU::HostWrite<u32>(guard, (codelist_base_address & 0x0000FFFF) + 0x61EF0000,
                               0x80001908);

  // Write a magic value to 'gameid' (codehandleronly does not actually read this).
  // This value will be read back and modified over time by HLE_Misc::GeckoCodeHandlerICacheFlush.
  PowerPC::MMU::HostWrite<u32>(guard, MAGIC_GAMEID, INSTALLER_BASE_ADDRESS);

  // Create GCT in memory
  PowerPC::MMU::HostWrite<u32>(guard, 0x00d0c0de, codelist_base_address);
  PowerPC::MMU::HostWrite<u32>(guard, 0x00d0c0de, codelist_base_address + 4);

  // Each code is 8 bytes (2 words) wide. There is a starter code and an end code.
  const u32 start_address = codelist_base_address + CODE_SIZE;
  const u32 end_address = codelist_end_address - CODE_SIZE;
  u32 next_address = start_address;

  // NOTE: Only active codes are in the list
  for (const GeckoCode& active_code : s_active_codes)
  {
    // If the code is not going to fit in the space we have left then we have to skip it
    if (next_address + active_code.codes.size() * CODE_SIZE > end_address)
    {
      NOTICE_LOG_FMT(ACTIONREPLAY,
                     "Too many GeckoCodes! Ran out of storage space in Game RAM. Could "
                     "not write: \"{}\". Need {} bytes, only {} remain.",
                     active_code.name, active_code.codes.size() * CODE_SIZE,
                     end_address - next_address);
      continue;
    }

    for (const GeckoCode::Code& code : active_code.codes)
    {
      PowerPC::MMU::HostWrite<u32>(guard, code.address, next_address);
      PowerPC::MMU::HostWrite<u32>(guard, code.data, next_address + 4);
      next_address += CODE_SIZE;
    }
  }

  WARN_LOG_FMT(ACTIONREPLAY, "GeckoCodes: Using {} of {} bytes", next_address - start_address,
               end_address - start_address);

  // Stop code. Tells the handler that this is the end of the list.
  PowerPC::MMU::HostWrite<u32>(guard, 0xF0000000, next_address);
  PowerPC::MMU::HostWrite<u32>(guard, 0x00000000, next_address + 4);
  PowerPC::MMU::HostWrite<u32>(guard, 0, HLE_TRAMPOLINE_ADDRESS);

  // Turn on codes
  PowerPC::MMU::HostWrite<u8>(guard, 1, INSTALLER_BASE_ADDRESS + 7);

  // Invalidate the icache and any asm codes
  auto& ppc_state = guard.GetSystem().GetPPCState();
  auto& memory = guard.GetSystem().GetMemory();
  auto& jit_interface = guard.GetSystem().GetJitInterface();
  for (u32 j = 0; j < (INSTALLER_END_ADDRESS - INSTALLER_BASE_ADDRESS); j += 32)
  {
    ppc_state.iCache.Invalidate(memory, jit_interface, INSTALLER_BASE_ADDRESS + j);
  }
  for (u32 j = 0; j < (codelist_end_address - codelist_base_address); j += 32)
  {
    ppc_state.iCache.Invalidate(memory, jit_interface, codelist_base_address + j);
  }
  Host_JitCacheInvalidation();
  return Installation::Installed;
}

// Gecko needs to participate in the savestate system because the handler is embedded within the
// game directly. The PC may be inside the code handler in the save state and the codehandler.bin
// on the disk may be different resulting in the PC pointing at a different instruction and then
// the game malfunctions or crashes. [Also, self-modifying codes will break since the
// modifications will be reset]
void DoState(PointerWrap& p)
{
  std::lock_guard codes_lock(s_active_codes_lock);
  p.Do(s_code_handler_installed);
  // FIXME: The active codes list will disagree with the embedded GCT
}

void Shutdown()
{
  std::lock_guard codes_lock(s_active_codes_lock);
  s_active_codes.clear();
  s_active_version_ids.clear();
  s_code_handler_installed = Installation::Uninstalled;
}

void RunCodeHandler(const Core::CPUThreadGuard& guard)
{
  // Project Rio: not skipped when cheats are disabled, the built-in codes always run
  // NOTE: Need to release the lock because of GUI deadlocks with PanicAlert in HostWrite_*
  {
    std::lock_guard codes_lock(s_active_codes_lock);
    if (s_code_handler_installed != Installation::Installed)
    {
      // Don't spam retry if the install failed. The corrupt / missing disk file is not likely to be
      // fixed within 1 frame of the last error.
      if (s_active_codes.empty() || s_code_handler_installed == Installation::Failed)
        return;
      s_code_handler_installed = InstallCodeHandlerLocked(guard);

      // A warning was already issued for the install failing
      if (s_code_handler_installed != Installation::Installed)
        return;
    }
  }

  auto& ppc_state = guard.GetSystem().GetPPCState();

  // We always do this to avoid problems with the stack since we're branching in random locations.
  // Even with function call return hooks (PC == LR), hand coded assembler won't necessarily
  // follow the ABI. [Volatile FPR, GPR, CR may not be volatile]
  // The codehandler will STMW all of the GPR registers, but we need to fix the Stack's Red
  // Zone, the LR, PC (return address) and the volatile floating point registers.
  // Build a function call stack frame.
  u32 SFP = ppc_state.gpr[1];                     // Stack Frame Pointer
  ppc_state.gpr[1] -= 256;                        // Stack's Red Zone
  ppc_state.gpr[1] -= 16 + 2 * 14 * sizeof(u64);  // Our stack frame
                                                  // (HLE_Misc::GeckoReturnTrampoline)
  ppc_state.gpr[1] -= 8;                          // Fake stack frame for codehandler
  ppc_state.gpr[1] &= 0xFFFFFFF0;                 // Align stack to 16bytes
  u32 SP = ppc_state.gpr[1];                      // Stack Pointer
  PowerPC::MMU::HostWrite<u32>(guard, SP + 8, SP);
  // SP + 4 is reserved for the codehandler to save LR to the stack.
  PowerPC::MMU::HostWrite<u32>(guard, SFP, SP + 8);  // Real stack frame
  PowerPC::MMU::HostWrite<u32>(guard, ppc_state.pc, SP + 12);
  PowerPC::MMU::HostWrite<u32>(guard, LR(ppc_state), SP + 16);
  PowerPC::MMU::HostWrite<u32>(guard, ppc_state.cr.Get(), SP + 20);
  // Registers FPR0->13 are volatile
  for (u32 i = 0; i < 14; ++i)
  {
    PowerPC::MMU::HostWrite<u64>(guard, ppc_state.ps[i].PS0AsU64(), SP + 24 + 2 * i * sizeof(u64));
    PowerPC::MMU::HostWrite<u64>(guard, ppc_state.ps[i].PS1AsU64(),
                                 SP + 24 + (2 * i + 1) * sizeof(u64));
  }
  DEBUG_LOG_FMT(ACTIONREPLAY,
                "GeckoCodes: Initiating phantom branch-and-link. "
                "PC = {:#010x}, SP = {:#010x}, SFP = {:#010x}",
                ppc_state.pc, SP, SFP);
  LR(ppc_state) = HLE_TRAMPOLINE_ADDRESS;
  ppc_state.pc = ppc_state.npc = ENTRY_POINT;
}

}  // namespace Gecko
