// Project Rio's functions that run alongside the emulated game: the stat tracker's hooks, golf mode,
// the on-screen overlays and the active tag set. Moved out of Core.h unchanged.

#pragma once

#include <map>
#include <optional>
#include <string>
#include <vector>

#include "Common/CommonTypes.h"

#include "Core/GeckoCodeConfig.h"
#include "Core/MSB_GenerateQuickMatchSetupGeckoCode.h"

#include "DiscIO/RioGameHash.h"

namespace Tag {
  class TagSet;
};

namespace Core
{
class CPUThreadGuard;
class System;

enum class GameName : u8 {
  UnknownGame = 0,
  MarioBaseball = 1,
  ToadstoolTour = 2,
};

enum class RelNumber : u16 {
  MainMenu = 4,
  InGame = 5,
};

// aGameMode, the mode picked from the main menu
enum class GameMode : u8 {
  Exhibition = 0,
  Practice = 2,
  Demo = 4,
  Challenge = 5,
  ToyField = 6,
  Minigames = 7,
};

// aMinigameID. Not "None", which X11 defines as a macro
enum class MinigameID : u8 {
  NoMinigame = 0,
  BobombDerby = 1,
  WallBall = 2,
  BarrelBatter = 3,
  ChainChompSprint = 4,
  PiranhaPanic = 5,
  StarDash = 6,
  GrandPrix = 7,
};

// aPausingSide, which team opened the pause menu
enum class PausingSide : u8 {
  Fielding = 0,
  Batting = 1,
};

// Hooks for Core.cpp
void RioOnBoot();
void RioOnCPUThreadStart();
void RioOnStop(Core::System& system);
void RioFrameUpdateOnCPUThread(Core::System& system);

void RunRioFunctions(const Core::CPUThreadGuard& guard);
bool IsGolfMode();

float u32ToFloat(u32 value);
void MSSBCalculateNextGolfer(const Core::CPUThreadGuard& guard, int& nextGolfer);
void MGTTCalculateNextGolfer(const Core::CPUThreadGuard& guard, int& nextGolfer);

void AutoGolfMode(const Core::CPUThreadGuard& guard);
void TrainingMode(const Core::CPUThreadGuard& guard);
void MSBQuickMatchBattingOrderMsg(const Core::CPUThreadGuard& guard, MSBQuickMatchGameState& state);
void DisplayPlayerNames(const Core::CPUThreadGuard& guard);
void SetAvgPing(const Core::CPUThreadGuard& guard);
void SetNetplayerUserInfo();
void RunDraftTimer(const Core::CPUThreadGuard& guard);
int GetNextGolferID();
// true for a controller port a person can play on (0->3). CPU teams and unset ports use higher values
bool IsHumanPort(int port);

using namespace Tag;

void SetNetplayGameID(u64 gameID);
std::optional<TagSet> GetActiveTagSet(bool netplay);
void SetTagSet(std::optional<TagSet> tagset, bool netplay);
bool isTagSetActive(std::optional<bool> netplay = std::nullopt);
bool isNetplay();
std::optional<std::vector<std::string>> GetTagSetGeckoString();
std::vector<int> GetTagSetGeckoVersionIds();
bool GameSupportsTagSets();

// The hash of the running copy of Mario Superstar Baseball. This is empty when the hash wouldn't
// describe what's running: the disc couldn't be read, was swapped after booting or has Riivolution
// patches, or it's another game.
// checked_on_boot is false if the hash was saved earlier, instead of calculated for this boot.
void SetRunningGameHash(std::optional<DiscIO::RioGameHash> hash, bool checked_on_boot = true);
std::optional<DiscIO::RioGameHash> GetRunningGameHash();
// Games are only submitted to Rio Web when this is true.
// False if the hash was saved earlier, so that a game mode picked after booting doesn't count.
bool IsRunningOriginalGame();

static const u32 aRelState = 0x800E877C;
static const u32 aBattingTeam = 0x80892990;   // team index (0 or 1), swaps each half inning
static const u32 aFieldingTeam = 0x80892994;  // team index (0 or 1), swaps each half inning
static const u32 aTeamPorts = 0x80892A78;     // u32[2], port (0->3) of each team. Also 0->3 for a CPU team, so check aTeamIsCPU
static const u32 aTeamIsCPU = 0x80892ACA;     // u8[2], 1 if the team is CPU controlled
static const u32 aIsField = 0x8089389B;
static const u32 aIsInGame = 0x80871A6D;
static const u32 aContactMade = 0x808909A1;
static const u32 aContactFrame = 0x80890976;
static const u32 aTypeOfContact = 0x808909A2;
static const u32 aChargeUp = 0x80890968;
static const u32 aChargeDown = 0x8089096C;
static const u32 aBallAngle = 0x808926D4;
static const u32 aBallPosition_X = 0x80890B38;
static const u32 aBallPosition_Y = 0x80890B3C;
static const u32 aBallPosition_Z = 0x80890B40;
static const u32 aBarrelBatterPort = 0x80890971; // port of character at bat in barrel batter & bom-omb derby
static const u32 aWallBallPort = 0x80890AD9; // port of character pitching in wall ball
static const u32 aMinigameID = 0x808980DE;  // MinigameID
static const u32 aPausingSide = 0x80895F48;  // PausingSide. Only valid while aIsPaused is set, and not set in Toy Field
static const u32 aIsPaused = 0x80895F45;
static const u32 aGameMode = 0x800E8703;  // GameMode
//static const u32 aMatchStarted = 0x8036F3B8;  // bool for if a game is in session
static const u32 aSceneId = 0x800E877F;
static const u32 aRelNumber = 0x800E877C;
static const u32 aHasMatchStarted = 0x80892AB5;

// toadstooltour addresses
static const u32 aDistanceRemainingToHole = 0x802D7368;
static const u32 aShotAccuracy = 0x804ECD30;
static const u32 aPowerMeterDistance = 0x804ECD54;
static const u32 aCurrentShotAimAngle = 0x804ECD5C;  // radians
static const u32 aSimLineEndpointX = 0x804ECD70;
static const u32 aSimLineEndpointZ = 0x804ECD74;
static const u32 aSimLineEndpointY = 0x804ECD78;
static const u32 aPreShotVerticalAdjustment = 0x804ECDA0;
static const u32 aPreShotHorizontalAdjustment = 0x804ECDA4;
static const u32 aActiveShotVerticalAdjustment = 0x804ECDA8;
static const u32 aActiveShotHorizontalAdjustment = 0x804ECDAC;
static const u32 aCurrentGolfer = 0x804E68FB; // 0-3, indicates current golfing player index
static const u32 aPlayer1Port = 0x804E6674; 
static const u32 aPlayer2Port = 0x804E6675;
static const u32 aPlayer3Port = 0x804E6676; 
static const u32 aPlayer4Port = 0x804E6677; 
static const u32 aPlayerCount = 0x804E68FA; // indicates total player count
static const u32 aIsGolfMatch = 0x80162B5F; // 1 if golfing session active; 0 on menus
}  // namespace Core
