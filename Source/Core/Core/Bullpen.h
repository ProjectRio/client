// Copyright 2026 Project Rio
// SPDX-License-Identifier: GPL-2.0-or-later

// Bullpen: a control server for driving the emulator from a test harness or an agent.
//
// When started (dolphin-emu-nogui --bullpen-port N), the emulator listens on 127.0.0.1:N for
// newline-delimited JSON requests, one connection at a time. A client can pause the game, run it
// for a number of frames or until memory conditions hold, read and write game memory, hold or
// script controller inputs, and save and load states. The Python side (bullpen) knows the game;
// this file only knows frames, memory and pads.
//
// It can also boot straight into a game state from a HUD file (--bullpen-hud), through the same boot
// code Fast Reset uses.

#pragma once

#include <array>
#include <optional>
#include <string>
#include <string_view>

#include "Common/CommonTypes.h"
#include "Core/MSB_NewMatch.h"
#include "Core/MSB_Roster.h"

struct GCPadStatus;

namespace Core
{
class CPUThreadGuard;
}

namespace Bullpen
{
struct Options
{
  u16 port = 0;
  // A HUD file (hud.json or decoded.hud.json) to boot into, via the Fast Reset boot code
  std::string hud_path;
  // A Quick Match to start instead of a HUD: see LoadQuickMatch
  std::string quick_match_path;
  // Break before the first frame runs, so a client controls the game from frame 0
  bool start_paused = false;
  // Turn on the client's Disable Replays option (its built-in gecko code), as players can
  bool no_replays = false;
  // Do everything a player's client does to draw the game, even with nothing to show it on
  bool draw = false;
  // Keep a copy of everything the stat tracker outputs in this folder, in the order it's
  // written: each stat file and HUD write, and each payload it would send to Rio Web (see
  // CaptureOutput). index.jsonl lists them, one line per write.
  std::string capture_dir;
  // A Rio Web server on this machine to send games to. Empty: nothing is sent anywhere
  std::string rio_web;
  // Players 1 and 2's Rio Keys, and the id of the game mode to play, both from that server
  std::vector<std::string> rio_keys;
  int tag_set = 0;
};

// What the client's Quick Match window holds
struct QuickMatch
{
  std::array<MSBRoster::Roster, 2> rosters;
  MSBNewMatch::Settings settings;
};
// Reads {"player1": roster, "player2": roster} and any of MSBNewMatch::Settings by name. A roster is
// what the client saves (see MSBRoster). Returns nullopt with a message on stderr if it can't
std::optional<QuickMatch> LoadQuickMatch(const std::string& path);

// Host thread, before boot. Returns false (with a message on stderr) if the HUD can't be loaded
// or the port can't be bound.
bool Start(const Options& options);
void Shutdown();
bool IsActive();

// CPU thread, once per emulated frame (from RunRioFunctions)
void OnFrame(const Core::CPUThreadGuard& guard);

// SI thread (CPU thread), on every controller poll: replaces the pad's state with the one the
// client set, if any
void ApplyPadOverride(int port, GCPadStatus* status);

// True when started with a capture folder. The stat tracker then builds the payloads it would
// send to Rio Web even for games it doesn't submit, so CaptureOutput can keep them.
bool IsCapturing();

// The stat tracker hands Bullpen each payload it sends, or would send, to Rio Web (kind is
// populate_db, ongoing_post or ongoing_update). Does nothing unless capturing. Stat files and
// HUDs need no call: Bullpen sees them through File::WriteStringToFile.
void CaptureOutput(const char* kind, std::string_view payload);

// A line in the output for a branch of the stat tracker that shows nowhere else, so that a game can
// be seen to have reached it. Printed once however many frames in a row say it. Only with Bullpen.
void Trace(std::string_view what);

// For BullpenRecording.cpp, which runs the tracker without booting a game
u64 CurrentFrame();
void SetCurrentFrame(u64 frame);
// Makes the folders the tracker writes to, loads the HUD's players and starts a capture; either
// path may be empty. Returns false with a message on stderr if it can't
bool PrepareOutputs(const std::string& hud_path, const std::string& capture_dir);
void FinishOutputs();
}  // namespace Bullpen
