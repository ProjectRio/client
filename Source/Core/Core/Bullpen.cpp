// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/Bullpen.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <deque>
#include <map>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <tuple>
#include <vector>

#ifdef _WIN32
#include <WinSock2.h>
#include <ws2tcpip.h>
using socket_t = SOCKET;
static constexpr socket_t INVALID_SOCK = INVALID_SOCKET;
static void CloseSocket(socket_t s)
{
  closesocket(s);
}
#else
#include <arpa/inet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <unistd.h>
using socket_t = int;
static constexpr socket_t INVALID_SOCK = -1;
static void CloseSocket(socket_t s)
{
  close(s);
}
#endif

#include <fmt/format.h>
#include <picojson.h>

#include "Common/BitUtils.h"
#include "Common/FileUtil.h"
#include "Common/IOFile.h"
#include "Common/HttpRequest.h"
#include "Common/RioWeb.h"
#include "Common/SocketContext.h"
#include "Common/StringUtil.h"
#include "Common/TagSet.h"
#include "Common/Thread.h"
#include "Core/BullpenRecording.h"
#include "Core/Config/MainSettings.h"
#include "Core/ConfigManager.h"
#include "Core/Core.h"
#include "Core/GeckoCodeConfig.h"
#include "Core/HLE/HLE.h"
#include "Core/HW/CPU.h"
#include "Core/HW/Memmap.h"
#include "Core/HW/ProcessorInterface.h"
#include "Core/Host.h"
#include "Core/LocalPlayersConfig.h"
#include "Core/MSB_HUDStateLoader.h"
#include "Core/MSB_StatTracker.h"
#include "Core/PowerPC/MMU.h"
#include "Core/State.h"
#include "Core/System.h"
#include "InputCommon/GCPadStatus.h"
#include "VideoCommon/FrameDumper.h"
#include "VideoCommon/OpcodeDecoding.h"

namespace Bullpen
{
namespace
{
constexpr int PROTOCOL_VERSION = 1;
constexpr size_t MAX_TRACE = 20000;
constexpr size_t MAX_SAMPLE_BYTES = 256 << 20;

struct Condition
{
  u32 addr = 0;
  int size = 1;
  std::string op = "==";
  u32 value = 0;
  u32 last = 0;  // for "changed"
};

struct Watch
{
  u32 addr = 0;
  int size = 1;
  u32 last = 0;
};

struct PadStep
{
  u32 frames = 1;
  GCPadStatus pad;
};

// A stretch of memory to hand back whole
struct Block
{
  u32 addr = 0;
  u32 len = 0;
};

// Everything the client has done to the game: the pads on each frame, and what it wrote or reset
// before the frame ran. Playing it back from the same start gives the same game (see CmdMovie)
struct InputEvent
{
  u64 frame = 0;
  bool reset = false;
  u32 addr = 0;
  int size = 1;
  u32 value = 0;
  bool code = false;
};

struct InputLog
{
  u64 start = 0;  // the frame it goes back to: the boot, or the last save state loaded
  std::vector<std::array<u64, 4>> pads;
  std::vector<InputEvent> events;
};

struct RunRequest
{
  bool active = false;
  bool done = false;
  bool matched = false;
  bool all = false;
  u64 max_frames = 0;  // 0 = no limit
  u64 frames_run = 0;
  std::vector<Condition> conditions;
  std::vector<Watch> watches;
  picojson::array trace;
  bool trace_truncated = false;
  std::vector<Block> blocks;
  u32 every = 0;  // keep the blocks as they are on every nth frame; 0: only on the last
  size_t sample_bytes = 0;
  std::vector<std::string> samples;
  std::string data;
};

std::atomic<bool> s_active{false};
std::atomic<bool> s_running{false};
std::thread s_server_thread;
socket_t s_listen_socket = INVALID_SOCK;
std::optional<Common::SocketContext> s_socket_context;

std::mutex s_mutex;
std::condition_variable s_cv;
u64 s_frame = 0;
bool s_break_pending = false;
RunRequest s_run;
std::array<std::optional<GCPadStatus>, 4> s_held_pads;
std::array<std::deque<PadStep>, 4> s_pad_scripts;
InputLog s_input_log;

// The whole game at one moment, kept in memory: the emulator, as a save state holds it, plus what a
// save state leaves out, the stat tracker and Bullpen's own frame count. So a restored game goes on
// as if the frames since had never run, in the stat file too.
struct Snapshot
{
  std::vector<u8> state;
  std::optional<StatTracker::Snapshot> tracker;
  bool loading_from_hud = false;
  u64 frame = 0;
  InputLog input_log;
};
std::map<std::string, Snapshot> s_snapshots;  // server thread only

// Where captures go (see WriteCapture), or empty. The game writes from the CPU thread and the
// server changes the folder, so hold s_capture_mutex
std::string s_capture_dir;
std::string s_hud_dir;
std::string s_stat_dir;
std::mutex s_capture_mutex;
u32 s_capture_seq = 0;
std::atomic<bool> s_capturing{false};

bool SetCaptureDir(std::string dir);

GCPadStatus NeutralPad()
{
  GCPadStatus pad;
  pad.stickX = GCPadStatus::MAIN_STICK_CENTER_X;
  pad.stickY = GCPadStatus::MAIN_STICK_CENTER_Y;
  pad.substickX = GCPadStatus::C_STICK_CENTER_X;
  pad.substickY = GCPadStatus::C_STICK_CENTER_Y;
  pad.isConnected = true;
  return pad;
}

// Where a request's address is: through the MMU, or, for the game's RAM at
// 0x80000000-0x817FFFFF, straight in physical memory when the CPU stopped with data translation
// off (in an interrupt handler, say), where those addresses aren't mapped. A frame can end there,
// so a run's watches and conditions would otherwise fail on some frames and not others.
struct Location
{
  u32 addr;
  PowerPC::RequestedAddressSpace space;
};

std::optional<Location> Locate(const Core::CPUThreadGuard& guard, u32 addr, u32 len = 1)
{
  using PowerPC::RequestedAddressSpace;
  const u32 last = addr + len - 1;
  if (PowerPC::MMU::HostIsRAMAddress(guard, addr) && PowerPC::MMU::HostIsRAMAddress(guard, last))
    return Location{addr, RequestedAddressSpace::Effective};
  if (addr >= 0x80000000 && last < 0x81800000 &&
      PowerPC::MMU::HostIsRAMAddress(guard, addr - 0x80000000, RequestedAddressSpace::Physical) &&
      PowerPC::MMU::HostIsRAMAddress(guard, last - 0x80000000, RequestedAddressSpace::Physical))
  {
    return Location{addr - 0x80000000, RequestedAddressSpace::Physical};
  }
  return std::nullopt;
}

// 0 if the address can't be read this frame (CheckAddress has already vetted it)
u32 ReadSized(const Core::CPUThreadGuard& guard, u32 addr, int size)
{
  const auto at = Locate(guard, addr, size);
  if (!at)
    return 0;
  switch (size)
  {
  case 1:
  {
    const auto r = PowerPC::MMU::HostTryReadU8(guard, at->addr, at->space);
    return r ? r->value : 0;
  }
  case 2:
  {
    const auto r = PowerPC::MMU::HostTryReadU16(guard, at->addr, at->space);
    return r ? r->value : 0;
  }
  default:
  {
    const auto r = PowerPC::MMU::HostTryReadU32(guard, at->addr, at->space);
    return r ? r->value : 0;
  }
  }
}

bool Holds(const Condition& c, u32 v)
{
  if (c.op == "==")
    return v == c.value;
  if (c.op == "!=")
    return v != c.value;
  if (c.op == "<")
    return v < c.value;
  if (c.op == "<=")
    return v <= c.value;
  if (c.op == ">")
    return v > c.value;
  if (c.op == ">=")
    return v >= c.value;
  if (c.op == "&")
    return (v & c.value) != 0;
  if (c.op == "changed")
    return v != c.last;
  return false;
}

// ---- JSON helpers ----

class RequestError : public std::exception
{
public:
  explicit RequestError(std::string msg) : m_msg(std::move(msg)) {}
  const char* what() const noexcept override { return m_msg.c_str(); }

private:
  std::string m_msg;
};

const picojson::value* Find(const picojson::object& o, const char* key)
{
  auto it = o.find(key);
  return it == o.end() || it->second.is<picojson::null>() ? nullptr : &it->second;
}

// Accepts a JSON number or a string such as "0x80892AB3"
u32 ToU32(const picojson::value& v, const char* what)
{
  if (v.is<double>())
    return static_cast<u32>(static_cast<s64>(v.get<double>()));
  if (v.is<std::string>())
  {
    try
    {
      return static_cast<u32>(std::stoul(v.get<std::string>(), nullptr, 0));
    }
    catch (...)
    {
    }
  }
  throw RequestError(fmt::format("'{}' must be a number or hex string", what));
}

u32 GetU32(const picojson::object& o, const char* key, std::optional<u32> fallback = std::nullopt)
{
  if (const picojson::value* v = Find(o, key))
    return ToU32(*v, key);
  if (fallback)
    return *fallback;
  throw RequestError(fmt::format("missing '{}'", key));
}

std::string GetString(const picojson::object& o, const char* key, const std::string& fallback)
{
  const picojson::value* v = Find(o, key);
  return v && v->is<std::string>() ? v->get<std::string>() : fallback;
}

bool GetBool(const picojson::object& o, const char* key, bool fallback)
{
  const picojson::value* v = Find(o, key);
  return v && v->is<bool>() ? v->get<bool>() : fallback;
}

int SizeOf(const picojson::object& o)
{
  const std::string type = GetString(o, "type", "");
  if (!type.empty())
  {
    if (type == "u8" || type == "s8")
      return 1;
    if (type == "u16" || type == "s16")
      return 2;
    if (type == "u32" || type == "s32" || type == "f32")
      return 4;
    throw RequestError("type must be u8, s8, u16, s16, u32, s32 or f32");
  }
  const u32 size = GetU32(o, "size", 1);
  if (size != 1 && size != 2 && size != 4)
    throw RequestError("size must be 1, 2 or 4");
  return static_cast<int>(size);
}

picojson::value Num(double d)
{
  return picojson::value(d);
}

picojson::value TypedValue(u32 raw, const std::string& type, int size)
{
  if (type == "s8")
    return Num(static_cast<s8>(raw));
  if (type == "s16")
    return Num(static_cast<s16>(raw));
  if (type == "s32")
    return Num(static_cast<s32>(raw));
  if (type == "f32")
    return Num(Common::BitCast<float>(raw));
  (void)size;
  return Num(raw);
}

void CheckAddress(const Core::CPUThreadGuard& guard, u32 addr, u32 len)
{
  if (!Locate(guard, addr, len))
  {
    throw RequestError(fmt::format("0x{:08X} is not a RAM address", addr));
  }
}

std::vector<Block> ParseBlocks(const Core::CPUThreadGuard& guard, const picojson::object& o)
{
  std::vector<Block> blocks;
  const picojson::value* read = Find(o, "read");
  if (!read)
    return blocks;
  if (!read->is<picojson::array>())
    throw RequestError("'read' must be a list of {addr, len}");
  size_t total = 0;
  for (const picojson::value& bv : read->get<picojson::array>())
  {
    if (!bv.is<picojson::object>())
      throw RequestError("each block must be an object");
    const auto& bo = bv.get<picojson::object>();
    const Block b{GetU32(bo, "addr"), GetU32(bo, "len")};
    total += b.len;
    if (b.len == 0 || total > 0x100000)
      throw RequestError("the blocks must be 1-1048576 bytes together");
    CheckAddress(guard, b.addr, b.len);
    blocks.push_back(b);
  }
  return blocks;
}

std::string ReadHex(const Core::CPUThreadGuard& guard, const std::vector<Block>& blocks)
{
  constexpr char DIGITS[] = "0123456789abcdef";
  std::string hex;
  const auto add = [&](u8 byte) {
    hex += DIGITS[byte >> 4];
    hex += DIGITS[byte & 0xF];
  };
  auto& memory = guard.GetSystem().GetMemory();
  for (const Block& b : blocks)
  {
    hex.reserve(hex.size() + b.len * 2);
    // Main memory, where the game keeps nearly everything, is there to read at once
    const u32 offset = b.addr & 0x3FFFFFFF;
    if ((b.addr >> 28) == 0x8 && u64{offset} + b.len <= memory.GetRamSizeReal())
    {
      const u8* const from = memory.GetRAM() + offset;
      std::for_each(from, from + b.len, add);
      continue;
    }
    for (u32 i = 0; i < b.len; ++i)
      add(static_cast<u8>(ReadSized(guard, b.addr + i, 1)));
  }
  return hex;
}

const char* StateName(Core::State state)
{
  switch (state)
  {
  case Core::State::Uninitialized:
    return "uninitialized";
  case Core::State::Paused:
    return "paused";
  case Core::State::Running:
    return "running";
  case Core::State::Stopping:
    return "stopping";
  case Core::State::Starting:
    return "starting";
  }
  return "unknown";
}

u16 ParseButtons(const picojson::object& o)
{
  static const std::pair<const char*, u16> names[] = {
      {"A", PAD_BUTTON_A},         {"B", PAD_BUTTON_B},         {"X", PAD_BUTTON_X},
      {"Y", PAD_BUTTON_Y},         {"Z", PAD_TRIGGER_Z},        {"L", PAD_TRIGGER_L},
      {"R", PAD_TRIGGER_R},        {"START", PAD_BUTTON_START}, {"UP", PAD_BUTTON_UP},
      {"DOWN", PAD_BUTTON_DOWN},   {"LEFT", PAD_BUTTON_LEFT},   {"RIGHT", PAD_BUTTON_RIGHT},
      {"DUP", PAD_BUTTON_UP},      {"DDOWN", PAD_BUTTON_DOWN},  {"DLEFT", PAD_BUTTON_LEFT},
      {"DRIGHT", PAD_BUTTON_RIGHT}};
  u16 buttons = 0;
  const picojson::value* v = Find(o, "buttons");
  if (!v)
    return 0;
  if (!v->is<picojson::array>())
    throw RequestError("'buttons' must be a list such as [\"A\", \"R\"]");
  for (const picojson::value& b : v->get<picojson::array>())
  {
    const std::string name = b.is<std::string>() ? b.get<std::string>() : "";
    bool found = false;
    for (const auto& [n, bit] : names)
    {
      if (name == n)
      {
        buttons |= bit;
        found = true;
      }
    }
    if (!found)
      throw RequestError(fmt::format("unknown button '{}'", name));
  }
  return buttons;
}

std::pair<u8, u8> ParseStick(const picojson::object& o, const char* key)
{
  const picojson::value* v = Find(o, key);
  if (!v)
    return {0x80, 0x80};
  if (!v->is<picojson::array>() || v->get<picojson::array>().size() != 2)
    throw RequestError(fmt::format("'{}' must be [x, y], each 0-255 with 128 centered", key));
  const auto& a = v->get<picojson::array>();
  return {static_cast<u8>(std::clamp<u32>(ToU32(a[0], key), 0, 255)),
          static_cast<u8>(std::clamp<u32>(ToU32(a[1], key), 0, 255))};
}

GCPadStatus ParsePad(const picojson::object& o)
{
  GCPadStatus pad = NeutralPad();
  pad.button = ParseButtons(o);
  std::tie(pad.stickX, pad.stickY) = ParseStick(o, "stick");
  std::tie(pad.substickX, pad.substickY) = ParseStick(o, "cstick");
  pad.triggerLeft = static_cast<u8>(GetU32(o, "l", (pad.button & PAD_TRIGGER_L) ? 255 : 0));
  pad.triggerRight = static_cast<u8>(GetU32(o, "r", (pad.button & PAD_TRIGGER_R) ? 255 : 0));
  pad.analogA = (pad.button & PAD_BUTTON_A) ? 0xFF : 0;
  pad.analogB = (pad.button & PAD_BUTTON_B) ? 0xFF : 0;
  return pad;
}

// A pad's state in 8 bytes: the buttons, both sticks and the triggers, as in the input log
u64 PackPad(const GCPadStatus& p)
{
  return (u64{p.button} << 48) | (u64{p.stickX} << 40) | (u64{p.stickY} << 32) |
         (u64{p.substickX} << 24) | (u64{p.substickY} << 16) | (u64{p.triggerLeft} << 8) |
         p.triggerRight;
}

GCPadStatus UnpackPad(u64 v)
{
  GCPadStatus pad = NeutralPad();
  pad.button = static_cast<u16>(v >> 48);
  pad.stickX = static_cast<u8>(v >> 40);
  pad.stickY = static_cast<u8>(v >> 32);
  pad.substickX = static_cast<u8>(v >> 24);
  pad.substickY = static_cast<u8>(v >> 16);
  pad.triggerLeft = static_cast<u8>(v >> 8);
  pad.triggerRight = static_cast<u8>(v);
  pad.analogA = (pad.button & PAD_BUTTON_A) ? 0xFF : 0;
  pad.analogB = (pad.button & PAD_BUTTON_B) ? 0xFF : 0;
  return pad;
}

// What a port's controller holds this frame. With Bullpen on, the client owns the pads: anything it
// hasn't set is neutral. Hold s_mutex
GCPadStatus CurrentPad(int port)
{
  if (!s_pad_scripts[port].empty())
    return s_pad_scripts[port].front().pad;
  return s_held_pads[port].value_or(NeutralPad());
}

int GetPort(const picojson::object& o)
{
  const u32 port = GetU32(o, "port", 0);
  if (port > 3)
    throw RequestError("port must be 0-3 (controller 1-4)");
  return static_cast<int>(port);
}

// ---- Commands ----

picojson::object CmdStatus()
{
  picojson::object r;
  r["protocol"] = Num(PROTOCOL_VERSION);
  r["state"] = picojson::value(StateName(Core::GetState()));
  r["started"] = picojson::value(Core::IsRunningAndStarted());
  r["game_id"] = picojson::value(SConfig::GetInstance().GetGameID());
  {
    std::lock_guard lk(s_mutex);
    r["frame"] = Num(static_cast<double>(s_frame));
    r["running_request"] = picojson::value(s_run.active);
  }
  r["stat_files_dir"] = picojson::value(File::GetUserPath(D_MSSBFILES_IDX));
  r["hud_files_dir"] = picojson::value(File::GetUserPath(D_HUDFILES_IDX));
  r["user_dir"] = picojson::value(File::GetUserPath(D_USER_IDX));
  return r;
}

void WaitForPause()
{
  auto& cpu = Core::System::GetInstance().GetCPU();
  for (int i = 0; i < 500 && cpu.GetState() == CPU::State::Running; ++i)
    std::this_thread::sleep_for(std::chrono::milliseconds(2));
}

picojson::object CmdPause()
{
  Core::SetState(Core::State::Paused);
  WaitForPause();
  return CmdStatus();
}

picojson::object CmdResume()
{
  {
    std::lock_guard lk(s_mutex);
    s_break_pending = false;
  }
  Core::SetState(Core::State::Running);
  return CmdStatus();
}

picojson::object CmdRun(const picojson::object& o)
{
  if (!Core::IsRunningAndStarted())
    throw RequestError("the game isn't running yet");

  RunRequest req;
  req.max_frames = GetU32(o, "frames", 0);
  req.all = GetString(o, "mode", "any") == "all";
  const double timeout_s = Find(o, "timeout") && Find(o, "timeout")->is<double>() ?
                               Find(o, "timeout")->get<double>() :
                               300.0;

  {
    Core::CPUThreadGuard guard(Core::System::GetInstance());
    if (const picojson::value* until = Find(o, "until"))
    {
      if (!until->is<picojson::array>())
        throw RequestError("'until' must be a list of conditions");
      for (const picojson::value& cv : until->get<picojson::array>())
      {
        if (!cv.is<picojson::object>())
          throw RequestError("each condition must be an object");
        const auto& co = cv.get<picojson::object>();
        Condition c;
        c.addr = GetU32(co, "addr");
        c.size = SizeOf(co);
        c.op = GetString(co, "op", "==");
        c.value = GetU32(co, "value", 0);
        CheckAddress(guard, c.addr, c.size);
        c.last = ReadSized(guard, c.addr, c.size);
        req.conditions.push_back(c);
      }
    }
    if (const picojson::value* watch = Find(o, "watch"))
    {
      if (!watch->is<picojson::array>())
        throw RequestError("'watch' must be a list of {addr, size}");
      for (const picojson::value& wv : watch->get<picojson::array>())
      {
        if (!wv.is<picojson::object>())
          throw RequestError("each watch must be an object");
        const auto& wo = wv.get<picojson::object>();
        Watch w;
        w.addr = GetU32(wo, "addr");
        w.size = SizeOf(wo);
        CheckAddress(guard, w.addr, w.size);
        w.last = ReadSized(guard, w.addr, w.size);
        req.watches.push_back(w);
      }
    }
    req.blocks = ParseBlocks(guard, o);
    req.every = GetU32(o, "every", 0);
  }
  // The pads to hold from here on: {"0": {buttons, stick, ...}, "1": null to let go}
  std::array<std::optional<std::optional<GCPadStatus>>, 4> pads;
  if (const picojson::value* pv = Find(o, "pads"))
  {
    if (!pv->is<picojson::object>())
      throw RequestError("'pads' must be an object of port to pad");
    for (const auto& [port, pad] : pv->get<picojson::object>())
    {
      if (port.size() != 1 || port[0] < '0' || port[0] > '3')
        throw RequestError("a port in 'pads' must be 0-3 (controller 1-4)");
      if (pad.is<picojson::object>())
        pads[port[0] - '0'] = std::optional(ParsePad(pad.get<picojson::object>()));
      else
        pads[port[0] - '0'] = std::optional<GCPadStatus>{};
    }
  }
  if (req.max_frames == 0 && req.conditions.empty())
    throw RequestError("give 'frames', 'until' or both");

  req.active = true;
  {
    std::lock_guard lk(s_mutex);
    if (s_run.active)
      throw RequestError("another run is in progress");
    s_run = std::move(req);
    s_break_pending = false;
    for (int port = 0; port < 4; ++port)
    {
      if (!pads[port])
        continue;
      s_held_pads[port] = *pads[port];
      s_pad_scripts[port].clear();
    }
  }

  const auto t0 = std::chrono::steady_clock::now();
  Core::SetState(Core::State::Running, false);

  std::unique_lock lk(s_mutex);
  const bool finished = s_cv.wait_for(lk, std::chrono::duration<double>(timeout_s),
                                      [] { return s_run.done || !s_running; });
  picojson::object r;
  if (!finished)
  {
    s_run.active = false;
    lk.unlock();
    Core::SetState(Core::State::Paused, false);
    WaitForPause();
    lk.lock();
  }
  const double elapsed =
      std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  r["matched"] = picojson::value(s_run.matched);
  r["timed_out"] = picojson::value(!finished);
  r["frames_run"] = Num(static_cast<double>(s_run.frames_run));
  r["frame"] = Num(static_cast<double>(s_frame));
  r["seconds"] = Num(elapsed);
  if (!s_run.watches.empty())
  {
    r["trace"] = picojson::value(s_run.trace);
    r["trace_truncated"] = picojson::value(s_run.trace_truncated);
  }
  if (!s_run.blocks.empty() && finished)
  {
    r["data"] = picojson::value(s_run.data);
    if (s_run.every != 0)
    {
      picojson::array samples;
      for (std::string& sample : s_run.samples)
        samples.emplace_back(std::move(sample));
      r["samples"] = picojson::value(samples);
    }
  }
  s_run = RunRequest{};
  lk.unlock();
  WaitForPause();
  return r;
}

picojson::object CmdRead(const picojson::object& o)
{
  const u32 addr = GetU32(o, "addr");
  const int size = SizeOf(o);
  const std::string type = GetString(o, "type", "");
  const u32 count = GetU32(o, "count", 1);
  if (count == 0 || count > 4096)
    throw RequestError("count must be 1-4096");

  Core::CPUThreadGuard guard(Core::System::GetInstance());
  CheckAddress(guard, addr, size * count);
  picojson::object r;
  if (count == 1 && !Find(o, "count"))
  {
    r["value"] = TypedValue(ReadSized(guard, addr, size), type, size);
  }
  else
  {
    picojson::array values;
    for (u32 i = 0; i < count; ++i)
      values.push_back(TypedValue(ReadSized(guard, addr + i * size, size), type, size));
    r["values"] = picojson::value(values);
  }
  return r;
}

picojson::object CmdReadBytes(const picojson::object& o)
{
  const u32 addr = GetU32(o, "addr");
  const u32 len = GetU32(o, "len");
  if (len == 0 || len > 0x100000)
    throw RequestError("len must be 1-1048576");
  Core::CPUThreadGuard guard(Core::System::GetInstance());
  CheckAddress(guard, addr, len);
  picojson::object r;
  r["hex"] = picojson::value(ReadHex(guard, {{addr, len}}));
  return r;
}

picojson::object CmdWrite(const picojson::object& o)
{
  const u32 addr = GetU32(o, "addr");
  const int size = SizeOf(o);
  const std::string type = GetString(o, "type", "");
  const picojson::value* v = Find(o, "value");
  if (!v)
    throw RequestError("missing 'value'");
  u32 raw;
  if (type == "f32")
    raw = Common::BitCast<u32>(static_cast<float>(v->is<double>() ? v->get<double>() : 0.0));
  else if (v->is<double>() && v->get<double>() < 0)
    raw = static_cast<u32>(static_cast<s32>(v->get<double>()));
  else
    raw = ToU32(*v, "value");

  Core::CPUThreadGuard guard(Core::System::GetInstance());
  CheckAddress(guard, addr, size);
  const Location at = *Locate(guard, addr, size);
  switch (size)
  {
  case 1:
    PowerPC::MMU::HostTryWriteU8(guard, raw, at.addr, at.space);
    break;
  case 2:
    PowerPC::MMU::HostTryWriteU16(guard, raw, at.addr, at.space);
    break;
  default:
    PowerPC::MMU::HostTryWriteU32(guard, raw, at.addr, at.space);
    break;
  }
  // An instruction: what was compiled from the old one has to go
  const bool code = GetBool(o, "code", false);
  {
    std::lock_guard lk(s_mutex);
    s_input_log.events.push_back({s_frame, false, addr, size, raw, code});
  }
  if (code)
    Core::System::GetInstance().GetPowerPC().ScheduleInvalidateCacheThreadSafe(at.addr);
  picojson::object r;
  r["value"] = TypedValue(ReadSized(guard, addr, size), type, size);
  return r;
}

picojson::object CmdPad(const picojson::object& o)
{
  const int port = GetPort(o);
  const GCPadStatus pad = ParsePad(o);
  std::lock_guard lk(s_mutex);
  s_held_pads[port] = pad;
  return {};
}

picojson::object CmdPadClear(const picojson::object& o)
{
  std::lock_guard lk(s_mutex);
  if (Find(o, "port"))
  {
    const int port = GetPort(o);
    s_held_pads[port].reset();
    s_pad_scripts[port].clear();
  }
  else
  {
    s_held_pads = {};
    for (auto& script : s_pad_scripts)
      script.clear();
  }
  return {};
}

picojson::object CmdPadScript(const picojson::object& o)
{
  const int port = GetPort(o);
  const picojson::value* steps = Find(o, "steps");
  if (!steps || !steps->is<picojson::array>())
    throw RequestError("'steps' must be a list of {frames, buttons, stick, ...}");
  std::deque<PadStep> parsed;
  for (const picojson::value& sv : steps->get<picojson::array>())
  {
    if (!sv.is<picojson::object>())
      throw RequestError("each step must be an object");
    const auto& so = sv.get<picojson::object>();
    PadStep step;
    step.frames = std::max<u32>(1, GetU32(so, "frames", 1));
    step.pad = ParsePad(so);
    parsed.push_back(step);
  }
  std::lock_guard lk(s_mutex);
  if (!GetBool(o, "append", false))
    s_pad_scripts[port].clear();
  u64 total = 0;
  for (auto& step : parsed)
    s_pad_scripts[port].push_back(step);
  for (const auto& step : s_pad_scripts[port])
    total += step.frames;
  picojson::object r;
  r["queued_frames"] = Num(static_cast<double>(total));
  return r;
}

picojson::object CmdSaveState(const picojson::object& o)
{
  const std::string path = GetString(o, "path", "");
  if (path.empty())
    throw RequestError("missing 'path'");
  State::SaveAs(path, true);
  picojson::object r;
  r["path"] = picojson::value(path);
  r["exists"] = picojson::value(File::Exists(path));
  return r;
}

picojson::object CmdLoadState(const picojson::object& o)
{
  const std::string path = GetString(o, "path", "");
  if (path.empty() || !File::Exists(path))
    throw RequestError("missing or nonexistent 'path'");
  {
    std::lock_guard lk(s_mutex);
    for (auto& script : s_pad_scripts)
      script.clear();
  }
  State::LoadAs(path);
  {
    std::lock_guard lk(s_mutex);
    s_input_log = {};
    s_input_log.start = s_frame;
  }
  picojson::object r;
  r["path"] = picojson::value(path);
  return r;
}

std::string GetSnapshotName(const picojson::object& o)
{
  const std::string name = GetString(o, "name", "");
  if (name.empty())
    throw RequestError("missing 'name'");
  return name;
}

picojson::object CmdSnapshot(const picojson::object& o)
{
  const std::string name = GetSnapshotName(o);
  if (!Core::IsRunningAndStarted())
    throw RequestError("the game isn't running yet");
  Core::CPUThreadGuard guard(Core::System::GetInstance());
  Snapshot snap;
  State::SaveToBuffer(snap.state);
  if (const StatTracker* tracker = Core::GetStatTracker())
    snap.tracker = tracker->takeSnapshot();
  snap.loading_from_hud = Gecko::isLoadingFromHUD;
  {
    std::lock_guard lk(s_mutex);
    snap.frame = s_frame;
    snap.input_log = s_input_log;
  }
  picojson::object r;
  r["frame"] = Num(static_cast<double>(snap.frame));
  r["bytes"] = Num(static_cast<double>(snap.state.size()));
  s_snapshots[name] = std::move(snap);
  return r;
}

// Clears the pads, so what runs next depends only on the snapshot and what the client sends
picojson::object CmdRestore(const picojson::object& o)
{
  const auto it = s_snapshots.find(GetSnapshotName(o));
  if (it == s_snapshots.end())
    throw RequestError("no snapshot of that name");
  Core::CPUThreadGuard guard(Core::System::GetInstance());
  Snapshot& snap = it->second;
  State::LoadFromBuffer(snap.state);
  if (StatTracker* tracker = Core::GetStatTracker(); tracker && snap.tracker)
    tracker->restoreSnapshot(*snap.tracker);
  Gecko::isLoadingFromHUD = snap.loading_from_hud;
  std::lock_guard lk(s_mutex);
  s_frame = snap.frame;
  s_input_log = snap.input_log;
  s_held_pads = {};
  for (auto& script : s_pad_scripts)
    script.clear();
  picojson::object r;
  r["frame"] = Num(static_cast<double>(s_frame));
  return r;
}

picojson::object CmdDropSnapshot(const picojson::object& o)
{
  if (s_snapshots.erase(GetSnapshotName(o)) == 0)
    throw RequestError("no snapshot of that name");
  return {};
}

// The console's reset button: the game reboots, with no goodbye to the stat tracker
picojson::object CmdReset(const picojson::object&)
{
  {
    std::lock_guard lk(s_mutex);
    s_input_log.events.push_back({s_frame, true});
  }
  Core::System::GetInstance().GetProcessorInterface().ResetButton_Tap();
  return {};
}

// Every input since the log's start, as runs of frames that hold the same four pads, and the
// writes and resets in between
picojson::object CmdMovie(const picojson::object&)
{
  std::lock_guard lk(s_mutex);
  picojson::array pads;
  const auto& log = s_input_log.pads;
  for (size_t i = 0; i < log.size();)
  {
    size_t end = i + 1;
    while (end < log.size() && log[end] == log[i])
      ++end;
    const auto& p = log[i];
    pads.emplace_back(picojson::array{
        Num(static_cast<double>(end - i)),
        picojson::value(fmt::format("{:016x}{:016x}{:016x}{:016x}", p[0], p[1], p[2], p[3]))});
    i = end;
  }
  picojson::array events;
  for (const InputEvent& e : s_input_log.events)
  {
    picojson::object ev;
    ev["frame"] = Num(static_cast<double>(e.frame));
    if (e.reset)
    {
      ev["reset"] = picojson::value(true);
    }
    else
    {
      ev["addr"] = Num(e.addr);
      ev["size"] = Num(e.size);
      ev["value"] = Num(e.value);
      ev["code"] = picojson::value(e.code);
    }
    events.emplace_back(ev);
  }
  picojson::object r;
  r["start"] = Num(static_cast<double>(s_input_log.start));
  r["frame"] = Num(static_cast<double>(s_frame));
  r["pads"] = picojson::value(pads);
  r["events"] = picojson::value(events);
  return r;
}

// Scripts all four pads from here on, given as "movie" gives them
picojson::object CmdPlayPads(const picojson::object& o)
{
  const picojson::value* runs = Find(o, "pads");
  if (!runs || !runs->is<picojson::array>())
    throw RequestError("'pads' must be a list of [frames, pads in hex]");
  std::array<std::deque<PadStep>, 4> parsed;
  for (const picojson::value& rv : runs->get<picojson::array>())
  {
    const auto* run = rv.is<picojson::array>() ? &rv.get<picojson::array>() : nullptr;
    if (!run || run->size() != 2 || !(*run)[1].is<std::string>())
      throw RequestError("each run of pads must be [frames, pads in hex]");
    const u32 frames = ToU32((*run)[0], "frames");
    const std::string& hex = (*run)[1].get<std::string>();
    if (frames == 0 || hex.size() != 64 ||
        hex.find_first_not_of("0123456789abcdef") != std::string::npos)
      throw RequestError("a run of pads must have at least 1 frame and 64 lowercase hex digits");
    for (int port = 0; port < 4; ++port)
      parsed[port].push_back(
          {frames, UnpackPad(std::stoull(hex.substr(port * 16, 16), nullptr, 16))});
  }
  std::lock_guard lk(s_mutex);
  s_held_pads = {};
  s_pad_scripts = std::move(parsed);
  return {};
}

// The stat file as it would be if the game ended now
picojson::object CmdStats(const picojson::object& o)
{
  Core::CPUThreadGuard guard(Core::System::GetInstance());
  StatTracker* tracker = Core::GetStatTracker();
  const std::string json =
      tracker ? tracker->getStatJSONNow(guard, GetBool(o, "decoded", true)) : std::string();
  if (json.empty())
    throw RequestError("the stat tracker has no game in progress");
  picojson::object r;
  r["json"] = picojson::value(json);
  return r;
}

picojson::object CmdCapture(const picojson::object& o)
{
  const std::string dir = GetString(o, "dir", "");
  Core::CPUThreadGuard guard(Core::System::GetInstance());
  if (!SetCaptureDir(dir))
    throw RequestError("can't make the capture folder " + dir);
  return {};
}

// Records the tracker's memory to a file (see BullpenRecording.h), or stops with no path
picojson::object CmdRecord(const picojson::object& o)
{
  const std::string path = GetString(o, "path", "");
  Core::CPUThreadGuard guard(Core::System::GetInstance());
  picojson::object r;
  if (path.empty())
  {
    std::string error;
    r["frames"] = Num(static_cast<double>(StopRecording(&error)));
    if (!error.empty())
      throw RequestError(error);
    return r;
  }
  std::vector<MemoryRegion> regions;
  const auto it = o.find("regions");
  if (it == o.end() || !it->second.is<picojson::array>())
    throw RequestError("missing 'regions'");
  for (const picojson::value& region : it->second.get<picojson::array>())
  {
    if (!region.is<picojson::array>() || region.get<picojson::array>().size() != 2)
      throw RequestError("a region is [address, size]");
    const auto& pair = region.get<picojson::array>();
    regions.push_back({ToU32(pair[0], "address"), ToU32(pair[1], "size")});
  }
  if (!StartRecording(path, std::move(regions)))
    throw RequestError("can't record to " + path + " (are the regions aligned, and in MEM1?)");
  return r;
}

// The frame dumper saves the next frame presented, so the client runs a frame or two after this.
// Needs a video backend that renders (Metal, OGL), not Null
picojson::object CmdScreenshot(const picojson::object& o)
{
  const std::string path = GetString(o, "path", "");
  if (path.empty())
    throw RequestError("missing 'path'");
  if (!g_frame_dumper)
    throw RequestError("no frame dumper: start the emulator with a video backend that renders");
  File::Delete(path);
  g_frame_dumper->SaveScreenshot(path);
  picojson::object r;
  r["path"] = picojson::value(path);
  return r;
}

picojson::object CmdStop()
{
  Host_Message(HostMessageID::WMUserStop);
  return {};
}

picojson::object Dispatch(const std::string& cmd, const picojson::object& o)
{
  if (cmd == "status" || cmd == "hello")
    return CmdStatus();
  if (cmd == "pause")
    return CmdPause();
  if (cmd == "resume")
    return CmdResume();
  if (cmd == "run")
    return CmdRun(o);
  if (cmd == "read")
    return CmdRead(o);
  if (cmd == "read_bytes")
    return CmdReadBytes(o);
  if (cmd == "write")
    return CmdWrite(o);
  if (cmd == "pad")
    return CmdPad(o);
  if (cmd == "pad_clear")
    return CmdPadClear(o);
  if (cmd == "pad_script")
    return CmdPadScript(o);
  if (cmd == "save_state")
    return CmdSaveState(o);
  if (cmd == "load_state")
    return CmdLoadState(o);
  if (cmd == "snapshot")
    return CmdSnapshot(o);
  if (cmd == "restore")
    return CmdRestore(o);
  if (cmd == "reset")
    return CmdReset(o);
  if (cmd == "movie")
    return CmdMovie(o);
  if (cmd == "play_pads")
    return CmdPlayPads(o);
  if (cmd == "drop_snapshot")
    return CmdDropSnapshot(o);
  if (cmd == "stats")
    return CmdStats(o);
  if (cmd == "record")
    return CmdRecord(o);
  if (cmd == "capture")
    return CmdCapture(o);
  if (cmd == "screenshot")
    return CmdScreenshot(o);
  if (cmd == "stop")
    return CmdStop();
  throw RequestError(fmt::format("unknown cmd '{}'", cmd));
}

std::string HandleLine(const std::string& line)
{
  picojson::value req;
  picojson::object resp;
  const std::string err = picojson::parse(req, line);
  if (!err.empty() || !req.is<picojson::object>())
  {
    resp["ok"] = picojson::value(false);
    resp["error"] = picojson::value("request must be a JSON object: " + err);
    return picojson::value(resp).serialize();
  }
  const auto& o = req.get<picojson::object>();
  if (const picojson::value* id = Find(o, "id"))
    resp["id"] = *id;
  try
  {
    const std::string cmd = GetString(o, "cmd", "");
    picojson::object result = Dispatch(cmd, o);
    for (auto& [k, v] : result)
      resp[k] = v;
    resp["ok"] = picojson::value(true);
  }
  catch (const std::exception& e)
  {
    resp["ok"] = picojson::value(false);
    resp["error"] = picojson::value(std::string(e.what()));
  }
  return picojson::value(resp).serialize();
}

bool SendAll(socket_t s, const std::string& data)
{
  size_t sent = 0;
  while (sent < data.size())
  {
    const auto n = send(s, data.data() + sent, static_cast<int>(data.size() - sent), 0);
    if (n <= 0)
      return false;
    sent += static_cast<size_t>(n);
  }
  return true;
}

void ServeClient(socket_t client)
{
  std::string buffer;
  char chunk[4096];
  while (s_running)
  {
    const auto n = recv(client, chunk, sizeof(chunk), 0);
    if (n <= 0)
      break;
    buffer.append(chunk, static_cast<size_t>(n));
    size_t pos;
    while ((pos = buffer.find('\n')) != std::string::npos)
    {
      std::string line = buffer.substr(0, pos);
      buffer.erase(0, pos + 1);
      if (!line.empty() && line.back() == '\r')
        line.pop_back();
      if (line.empty())
        continue;
      if (!SendAll(client, HandleLine(line) + "\n"))
        return;
    }
  }
}

void ServerLoop()
{
  Common::SetCurrentThreadName("Bullpen");
  while (s_running)
  {
    const socket_t client = accept(s_listen_socket, nullptr, nullptr);
    if (client == INVALID_SOCK)
      continue;
    int one = 1;
    setsockopt(client, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&one), sizeof(one));
    ServeClient(client);
    CloseSocket(client);
  }
}

bool PrepareHudBoot(const std::string& path)
{
  std::string json;
  if (!ReadHUDFile(path, json))
  {
    fprintf(stderr, "Bullpen: can't read HUD file %s\n", path.c_str());
    return false;
  }
  picojson::value v;
  if (!picojson::parse(v, json).empty() || !v.is<picojson::object>())
  {
    fprintf(stderr, "Bullpen: HUD file isn't a JSON object\n");
    return false;
  }
  const auto& o = v.get<picojson::object>();
  const std::string away = GetString(o, "Away Player", "");
  const std::string home = GetString(o, "Home Player", "");
  const bool away_cpu = away == "CPU" || away.empty();
  const bool home_cpu = home == "CPU" || home.empty();
  if (away_cpu && home_cpu)
  {
    fprintf(stderr, "Bullpen: the HUD needs at least one human player\n");
    return false;
  }
  // Player 1 (controller 1) is the away player unless the away team is the CPU
  const std::string p1 = away_cpu ? home : away;
  const std::string p2 = away_cpu || home_cpu ? "" : home;

  MSBQuickMatchGameState state;
  if (!LoadStateFromHudJson(json, state, p1, p2))
  {
    fprintf(stderr, "Bullpen: the client's HUD loader refused %s (see the log)\n", path.c_str());
    return false;
  }
  Gecko::HUDState = state;
  Gecko::setFastResetFromHUD(true);

  // The stat tracker names local players from the local player config
  LocalPlayers::m_local_player_1 = LocalPlayers::LocalPlayers::Player{p1, "0"};
  LocalPlayers::m_local_player_2 =
      LocalPlayers::LocalPlayers::Player{p2.empty() ? "No Player Selected" : p2, "0"};
  fprintf(stderr, "Bullpen: booting from HUD %s (P1=%s, P2=%s)\n", path.c_str(), p1.c_str(),
          p2.empty() ? "CPU" : p2.c_str());
  return true;
}

// What the Quick Match window's Start button does (MainWindow::StartMatch)
bool PrepareQuickMatch(const std::string& path)
{
  const std::optional<QuickMatch> match = LoadQuickMatch(path);
  if (!match)
    return false;
  if (!Tag::AllowsQuickMatch(Core::GetActiveTagSet(false)))
  {
    fprintf(stderr, "Bullpen: the game mode doesn't allow Quick Match\n");
    return false;
  }
  const std::optional<MSBQuickMatchGameState> state =
      MSBNewMatch::Create(match->rosters[0], match->rosters[1], match->settings);
  if (!state)
  {
    fprintf(stderr, "Bullpen: Quick Match refused the rosters or settings (roster problems: %zu, %zu)\n",
            MSBRoster::GetProblems(match->rosters[0]).size(),
            MSBRoster::GetProblems(match->rosters[1]).size());
    return false;
  }
  Gecko::HUDState = *state;
  Gecko::setFastResetFromHUD(true);

  LocalPlayers::m_local_player_1 = LocalPlayers::LocalPlayers::Player{"Bullpen", "0"};
  LocalPlayers::m_local_player_2 = LocalPlayers::LocalPlayers::Player{
      match->settings.player2_cpu_level ? "No Player Selected" : "Bullpen 2", "0"};
  fprintf(stderr, "Bullpen: Quick Match from %s\n", path.c_str());
  return true;
}

// ---- Capture: a copy of every stat tracker output, in write order ----
//
// Each output goes to <capture dir>/<seq>_<group>_<name>, and index.jsonl gets a line
// {"seq", "frame", "group", "name", "file"}: group is hud or stat for files the tracker writes
// (name is the file's name) and web for a Rio Web payload (name is its kind).

void WriteCapture(const std::string& group, const std::string& name, std::string_view payload)
{
  u64 frame;
  {
    std::lock_guard lk(s_mutex);
    frame = s_frame;
  }
  std::lock_guard lk(s_capture_mutex);
  if (s_capture_dir.empty())
    return;
  ++s_capture_seq;
  const std::string file = fmt::format("{:05}_{}_{}", s_capture_seq, group, name);
  File::IOFile(s_capture_dir + file, "wb").WriteBytes(payload.data(), payload.size());

  picojson::object line;
  line["seq"] = Num(s_capture_seq);
  line["frame"] = Num(static_cast<double>(frame));
  line["group"] = picojson::value(group);
  line["name"] = picojson::value(name);
  line["file"] = picojson::value(file);
  const std::string text = picojson::value(line).serialize() + "\n";
  File::IOFile(s_capture_dir + "index.jsonl", "ab").WriteBytes(text.data(), text.size());
}

// File::WriteStringToFile's observer: keeps the files written to the HUD and stat file folders
void OnFileWrite(const std::string& filename, std::string_view str, bool append)
{
  for (const auto& [dir, group] : {std::pair{&s_hud_dir, "hud"}, std::pair{&s_stat_dir, "stat"}})
  {
    if (filename.size() > dir->size() && filename.compare(0, dir->size(), *dir) == 0)
    {
      // The tracker never appends to these, so an append would be a change to look at
      WriteCapture(group, (append ? "append." : "") + filename.substr(dir->size()), str);
      return;
    }
  }
}

// Starts a new capture in this folder, counting from 1 again; "" stops capturing
bool SetCaptureDir(std::string dir)
{
  if (!dir.empty() && dir.back() != '/' && dir.back() != '\\')
    dir += '/';
  if (!dir.empty() && !File::CreateFullPath(dir))
    return false;
  std::lock_guard lk(s_capture_mutex);
  s_hud_dir = File::GetUserPath(D_HUDFILES_IDX);
  s_stat_dir = File::GetUserPath(D_MSSBFILES_IDX);
  s_capture_dir = std::move(dir);
  s_capture_seq = 0;
  if (!s_capture_dir.empty())
    File::Delete(s_capture_dir + "index.jsonl");  // an earlier capture's, which this would add to
  s_capturing = !s_capture_dir.empty();
  File::SetWriteObserver(s_capturing ? OnFileWrite : nullptr);
  return true;
}
}  // namespace

std::optional<QuickMatch> LoadQuickMatch(const std::string& path)
{
  std::string json;
  picojson::value v;
  if (!File::ReadFileToString(path, json) || !picojson::parse(v, json).empty() ||
      !v.is<picojson::object>())
  {
    fprintf(stderr, "Bullpen: can't read a Quick Match from %s\n", path.c_str());
    return std::nullopt;
  }

  QuickMatch match;
  for (size_t i = 0; i < match.rosters.size(); i++)
  {
    const picojson::value& roster = v.get(i == 0 ? "player1" : "player2");
    std::string error;
    std::optional<MSBRoster::Roster> read = MSBRoster::FromJson(roster.serialize(), &error);
    if (!read)
    {
      fprintf(stderr, "Bullpen: player %zu's roster can't be read: %s\n", i + 1, error.c_str());
      return std::nullopt;
    }
    match.rosters[i] = std::move(*read);
  }

  const auto number = [&](const char* key, u8* to) {
    if (v.get(key).is<double>())
      *to = static_cast<u8>(v.get(key).get<double>());
  };
  const auto flag = [&](const char* key, bool* to) {
    if (v.get(key).is<bool>())
      *to = v.get(key).get<bool>();
  };
  const auto level = [&](const char* key, std::optional<u8>* to) {
    if (v.get(key).is<double>())
      *to = static_cast<u8>(v.get(key).get<double>());
  };
  number("stadium", &match.settings.stadium);
  number("innings", &match.settings.innings);
  number("player2_port", &match.settings.player2_port);
  flag("star_skills", &match.settings.star_skills);
  flag("mercy", &match.settings.mercy);
  flag("player1_is_home", &match.settings.player1_is_home);
  level("player1_cpu_level", &match.settings.player1_cpu_level);
  level("player2_cpu_level", &match.settings.player2_cpu_level);
  return match;
}

bool PrepareOutputs(const std::string& hud_path, const std::string& capture_dir)
{
  // Whatever the game, a test never reaches the live site
  Common::RioWeb::SetOffline();

  // The tracker writes its files with WriteStringToFile, which doesn't create folders. The Qt
  // frontend makes them at startup; NoGUI doesn't
  File::CreateFullPath(File::GetUserPath(D_MSSBFILES_IDX));
  File::CreateFullPath(File::GetUserPath(D_HUDFILES_IDX));

  if (!hud_path.empty() && !PrepareHudBoot(hud_path))
    return false;

  if (!capture_dir.empty() && !SetCaptureDir(capture_dir))
  {
    fprintf(stderr, "Bullpen: can't make the capture folder %s\n", capture_dir.c_str());
    return false;
  }
  s_active = true;
  return true;
}

void FinishOutputs()
{
  SetCaptureDir("");
  s_active = false;
}

u64 CurrentFrame()
{
  std::lock_guard lk(s_mutex);
  return s_frame;
}

void SetCurrentFrame(u64 frame)
{
  std::lock_guard lk(s_mutex);
  s_frame = frame;
}

// Points the client at a Rio Web on this machine and picks a game mode from it, as a player does:
// from the ones that server lists for player 1's key
static bool UseRioWeb(const Options& options)
{
  if (options.rio_web.empty())
  {
    if (options.tag_set == 0 && options.rio_keys.empty())
      return true;
    fprintf(stderr, "Bullpen: a game mode and Rio Keys need a Rio Web server on this machine\n");
    return false;
  }
  if (!Common::RioWeb::SetLocal(options.rio_web))
  {
    fprintf(stderr, "Bullpen: %s isn't a server on this machine, such as http://127.0.0.1:5000\n",
            options.rio_web.c_str());
    return false;
  }
  if (options.tag_set == 0)
    return true;
  if (options.rio_keys.empty())
  {
    fprintf(stderr, "Bullpen: a game mode needs player 1's Rio Key\n");
    return false;
  }
  Common::HttpRequest http;
  const auto tag_sets = Tag::getAvailableTagSets(http, options.rio_keys[0]);
  const auto found = tag_sets.find(options.tag_set);
  if (found == tag_sets.end())
  {
    fprintf(stderr, "Bullpen: Rio Web lists no game mode %d for player 1\n", options.tag_set);
    return false;
  }
  Core::SetTagSet(found->second, false);
  return true;
}

bool Start(const Options& options)
{
  if (!PrepareOutputs("", options.capture_dir) || !UseRioWeb(options))
    return false;
  // After the game mode, which a HUD has to match
  if (!options.hud_path.empty() && !PrepareHudBoot(options.hud_path))
    return false;
  if (!options.quick_match_path.empty() && !PrepareQuickMatch(options.quick_match_path))
    return false;
  if (!options.rio_keys.empty())
  {
    // Without a HUD there are no names yet
    auto& player1 = LocalPlayers::m_local_player_1;
    auto& player2 = LocalPlayers::m_local_player_2;
    if (options.hud_path.empty())
    {
      player1.username = "Bullpen";
      player2.username = "Bullpen 2";
    }
    player1.userid = options.rio_keys[0];
    if (options.rio_keys.size() > 1 && player2.username != "No Player Selected")
      player2.userid = options.rio_keys[1];
  }

  // The Null backend shows nothing, but Dolphin still decodes every texture and vertex for it, about
  // half of a run's time. Skipping that changes nothing the game can see
  OpcodeDecoder::g_skip_drawing =
      !options.draw && Config::Get(Config::MAIN_GFX_BACKEND) == "Null";

  s_socket_context.emplace();
  s_listen_socket = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
  if (s_listen_socket == INVALID_SOCK)
  {
    fprintf(stderr, "Bullpen: can't create a socket\n");
    return false;
  }
  int one = 1;
#ifdef _WIN32
  // On Windows SO_REUSEADDR would let two emulators listen on one port, and a test could reach the
  // wrong one
  constexpr int port_option = SO_EXCLUSIVEADDRUSE;
#else
  constexpr int port_option = SO_REUSEADDR;
#endif
  setsockopt(s_listen_socket, SOL_SOCKET, port_option, reinterpret_cast<const char*>(&one),
             sizeof(one));
  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_port = htons(options.port);
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);  // never reachable from another machine
  if (bind(s_listen_socket, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0 ||
      listen(s_listen_socket, 1) != 0)
  {
    fprintf(stderr, "Bullpen: can't listen on 127.0.0.1:%u\n", options.port);
    CloseSocket(s_listen_socket);
    s_listen_socket = INVALID_SOCK;
    return false;
  }

  {
    std::lock_guard lk(s_mutex);
    s_frame = 0;
    s_break_pending = options.start_paused;
    s_run = RunRequest{};
  }
  if (options.no_replays)
    Gecko::setDisableReplaysLocal(true);
  s_running = true;
  s_active = true;
  s_server_thread = std::thread(ServerLoop);
  fprintf(stderr, "BULLPEN READY 127.0.0.1:%u\n", options.port);
  fflush(stderr);
  return true;
}

void Shutdown()
{
  if (!s_active)
    return;
  File::SetWriteObserver(nullptr);
  s_running = false;
  s_active = false;
  s_cv.notify_all();
#ifdef _WIN32
  shutdown(s_listen_socket, SD_BOTH);
#else
  shutdown(s_listen_socket, SHUT_RDWR);
#endif
  CloseSocket(s_listen_socket);
  s_listen_socket = INVALID_SOCK;
  if (s_server_thread.joinable())
    s_server_thread.detach();  // a client may still be connected; the process is exiting
}

bool IsActive()
{
  return s_active;
}

bool IsCapturing()
{
  return s_active && s_capturing;
}

void Trace(std::string_view what)
{
  static std::string s_last;
  if (!s_active || s_last == what)
    return;
  s_last = what;
  fmt::print("Bullpen: {}\n", what);
  std::fflush(stdout);
}

void CaptureOutput(const char* kind, std::string_view payload)
{
  if (!IsCapturing())
    return;
  WriteCapture("web", kind, payload);
}

// Half of what the game does each frame is for a picture and sound nobody gets. This takes out the
// drawing of its models (their skin and polygons, not the bones that place them) and the reverb, and
// has the host work out square roots. The game reads none of it back, but its luck depends on how
// long a frame takes, so a game can go differently from one played with --bullpen-draw. Both are
// right: python -m bullpen.test --all checks games played each way
static void SkipDrawingCode(const Core::CPUThreadGuard& guard)
{
  struct Function
  {
    u32 addr;
    u32 first_instruction;  // so a disc with other code is left alone
  };
  // main.dol: DOVARender, DOVARenderSkin, HandleReverb, and C3's skinning (SKN1Vecs16Norms16,
  // SKN2Vecs16Norms16 and SKNAccVecs16Norms16Iu16, two of each)
  constexpr std::array<Function, 9> skipped{{{0x800BC0C4, 0x9421FF00},
                                             {0x800BC7E8, 0x9421FFF0},
                                             {0x800DEFA8, 0x9421FF40},
                                             {0x800BFE90, 0x9421FFC0},
                                             {0x800BFF9C, 0x9421FFC0},
                                             {0x800C00A8, 0x9421FF60},
                                             {0x800C02C8, 0x9421FF60},
                                             {0x800C04E8, 0x9421FF60},
                                             {0x800C0630, 0x9421FF60}}};
  constexpr Function sqrt{0x800A0D08, 0x9421FFE0};  // __ieee754_sqrt
  constexpr u32 BLR = 0x4E800020;

  const auto is_there = [&](const Function& f) {
    return PowerPC::MMU::HostRead_U32(guard, f.addr) == f.first_instruction;
  };
  if (!std::all_of(skipped.begin(), skipped.end(), is_there) || !is_there(sqrt))
    return;
  auto& system = guard.GetSystem();
  for (const Function& f : skipped)
  {
    PowerPC::MMU::HostWrite_U32(guard, BLR, f.addr);
    system.GetPowerPC().ScheduleInvalidateCacheThreadSafe(f.addr);
  }
  HLE::Patch(system, sqrt.addr, "BullpenSqrt");
  system.GetPowerPC().ScheduleInvalidateCacheThreadSafe(sqrt.addr);
}

void OnFrame(const Core::CPUThreadGuard& guard)
{
  if (!s_active)
    return;

  if (OpcodeDecoder::g_skip_drawing && s_frame == 0)
    SkipDrawingCode(guard);

  bool do_break = false;
  {
    std::lock_guard lk(s_mutex);
    s_input_log.pads.push_back(
        {PackPad(CurrentPad(0)), PackPad(CurrentPad(1)), PackPad(CurrentPad(2)), PackPad(CurrentPad(3))});
    ++s_frame;

    // Advance controller scripts by one frame
    for (auto& script : s_pad_scripts)
    {
      if (!script.empty() && --script.front().frames == 0)
        script.pop_front();
    }

    if (s_break_pending)
    {
      s_break_pending = false;
      do_break = true;
    }

    if (s_run.active)
    {
      ++s_run.frames_run;
      for (Watch& w : s_run.watches)
      {
        const u32 v = ReadSized(guard, w.addr, w.size);
        if (v != w.last)
        {
          if (s_run.trace.size() < MAX_TRACE)
          {
            picojson::object t;
            t["frame"] = Num(static_cast<double>(s_frame));
            t["addr"] = picojson::value(fmt::format("0x{:08X}", w.addr));
            t["old"] = Num(w.last);
            t["new"] = Num(v);
            s_run.trace.emplace_back(t);
          }
          else
          {
            s_run.trace_truncated = true;
          }
          w.last = v;
        }
      }

      bool matched = false;
      if (!s_run.conditions.empty())
      {
        matched = s_run.all;
        for (Condition& c : s_run.conditions)
        {
          const u32 v = ReadSized(guard, c.addr, c.size);
          const bool holds = Holds(c, v);
          c.last = v;
          if (s_run.all)
            matched = matched && holds;
          else
            matched = matched || holds;
        }
      }

      const bool over =
          matched || (s_run.max_frames != 0 && s_run.frames_run >= s_run.max_frames);
      if (!s_run.blocks.empty())
      {
        const bool sample = s_run.every != 0 && s_run.frames_run % s_run.every == 0 &&
                            s_run.sample_bytes < MAX_SAMPLE_BYTES;
        if (over || sample)
          s_run.data = ReadHex(guard, s_run.blocks);
        if (sample)
        {
          s_run.sample_bytes += s_run.data.size();
          s_run.samples.push_back(s_run.data);
        }
      }
      if (over)
      {
        s_run.matched = matched;
        s_run.active = false;
        s_run.done = true;
        do_break = true;
      }
    }
  }

  if (do_break)
  {
    guard.GetSystem().GetCPU().Break();
    s_cv.notify_all();
  }
}

void ApplyPadOverride(int port, GCPadStatus* status)
{
  if (!s_active || port < 0 || port > 3)
    return;
  std::lock_guard lk(s_mutex);
  *status = CurrentPad(port);
}
}  // namespace Bullpen
