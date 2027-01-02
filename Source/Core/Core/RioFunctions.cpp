// Project Rio's functions that run alongside the emulated game: the stat tracker's hooks, golf mode,
// the on-screen overlays and the active tag set. Moved out of Core.cpp unchanged; Core.cpp and
// PatchEngine.cpp only call into here.

#include "Core/RioFunctions.h"

#include <array>
#include <cmath>
#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <fmt/format.h>

#include "Common/Config/Config.h"
#include "Common/Logging/Log.h"
#include "Common/TagSet.h"

#include "Core/Config/GraphicsSettings.h"
#include "Core/ConfigManager.h"
#include "Core/Core.h"
#include "Core/GeckoCodeConfig.h"
#include "Core/LocalPlayersConfig.h"
#include "Core/MSB_StatTracker.h"
#include "Core/Movie.h"
#include "Core/NetPlayClient.h"
#include "Core/NetPlayProto.h"
#include "Core/PowerPC/MMU.h"
#include "Core/System.h"

#include "VideoCommon/OnScreenDisplay.h"

namespace Core
{
static std::optional<TagSet> tagset_local = std::nullopt;
static std::optional<TagSet> tagset_netplay = std::nullopt;
static bool previousContactMade = false;
static bool runNetplayGameFunctions = true;

static int avgPing = 0;
static int nPing = 0;
static int nLagSpikes = 0;
static int previousPing = 50;

static int draftTimer = 0;
static int nextGolferID = 0;

static std::unique_ptr<StatTracker> s_stat_tracker;

static GameName mGameBeingPlayed = GameName::UnknownGame;
static std::mutex s_running_game_hash_mutex;
static std::optional<DiscIO::RioGameHash> s_running_game_hash;
static bool s_running_game_was_checked = false;
const std::map<std::string, GameName> mGameMap = {{"GYQE01", GameName::MarioBaseball},
                                                  {"GFTE01", GameName::ToadstoolTour}};

// Called from Core.cpp's Init(), before the emulation thread starts: LoadPatches() already needs to
// know whether the game supports tag sets.
void RioOnBoot()
{
  // initialize current game variable
  std::string game_id = SConfig::GetInstance().GetGameID();
  if (Core::mGameMap.find(game_id) == mGameMap.end())
    mGameBeingPlayed = GameName::UnknownGame;
  else
    mGameBeingPlayed = mGameMap.at(game_id);
}

// Called from Core.cpp's CpuThread(), before the game runs
void RioOnCPUThreadStart()
{
  if (!s_stat_tracker) {
    s_stat_tracker = std::make_unique<StatTracker>();
    s_stat_tracker->init();
    std::cout << "Init stat tracker" << std::endl;
  }
}

// Called from Core.cpp's Stop(), after the CPU has stopped
void RioOnStop(Core::System& system)
{
  // ASSERT(Core::IsCPUThread());
  // There's no stat tracker yet if the game was stopped while booting. In netplay, this happens when
  // another player's copy of the game isn't allowed.
  if (mGameBeingPlayed == GameName::MarioBaseball && s_stat_tracker)
  {
    Core::CPUThreadGuard guard(system);

    s_stat_tracker->dumpGame(guard);
    std::cout << "Emulation stopped. Dumping game." << std::endl;
    s_stat_tracker->init();
  }
}

// Called from Core.cpp's FrameUpdateOnCPUThread(). Replaces Dolphin's SendTimeBase(): Mario Superstar
// Baseball uses its own checksum to detect desyncs (see RunRioFunctions()).
void RioFrameUpdateOnCPUThread(Core::System& system)
{
  if (NetPlay::IsNetPlayRunning() && Core::IsRunning(system))
  {
    if (mGameBeingPlayed != GameName::MarioBaseball)
      NetPlay::NetPlayClient::SendTimeBase();

    else if (s_stat_tracker)
    {
      // Figure out if client is hosting via netplay settings. Could use local player as well
      //bool is_hosting = NetPlay::GetNetSettings().m_IsHosting;
      std::string opponent_name = "";
      /*
      for (auto player : NetPlay::NetPlayClient::GetPlayers()){
        if (!NetPlay::NetPlayClient::IsLocalPlayer(player.pid)){
          opponent_name = player.name;
          break;
        }
      }*/
      s_stat_tracker->setNetplaySession(true, opponent_name);
    }
  }
  else if (s_stat_tracker && mGameBeingPlayed == GameName::MarioBaseball)
  {
    s_stat_tracker->setNetplaySession(false);
  }
}

// this function is called from PatchEngine.cpp (ApplyFramePatches()) safely
// we can do memory reads/writes without worrying
// anything that needs to read or write to memory should be getting run from here
void RunRioFunctions(const Core::CPUThreadGuard& guard)
{
  auto& system = Core::System::GetInstance();
  u64 frame = system.GetMovie().GetCurrentFrame();

  if (mGameBeingPlayed == GameName::MarioBaseball)
  {
    s_stat_tracker->Run(guard);

    // Boot to main menu if there is an active tagset
    if (PowerPC::MMU::HostRead<u16>(guard, aRelState) == 0 && isTagSetActive())
    {
      PowerPC::MMU::HostWrite<u32>(guard, 0x38600005, 0x8063F964);
    }
    if (!s_stat_tracker->isGameInProgress())
    {
      runNetplayGameFunctions = true;
    }

    if (NetPlay::IsNetPlayRunning())
    {
      // send checksum for desync detection
      if (frame % 60 == 0)
      {
        u8 checksumId = (frame / 60) & 0xF;
        u32 checksum = PowerPC::MMU::HostRead<u32>(guard, 0x802EBFB8);
        NetPlay::NetPlayClient::SendChecksum(checksumId, frame, checksum);
      }
      if (runNetplayGameFunctions)
      {
        SetNetplayerUserInfo();
        runNetplayGameFunctions = false;
      }
    }
    SetAvgPing(guard);
    if (frame % 60 == 0) // if it's the 1st frame of second
      RunDraftTimer(guard);
  }

  DisplayPlayerNames(guard);
  if (Gecko::isLoadingFromHUD && !Gecko::HUDState.isNewMatch &&
      mGameBeingPlayed == GameName::MarioBaseball)
  {
    MSBQuickMatchBattingOrderMsg(guard, Gecko::HUDState);
  }
  AutoGolfMode(guard);
  TrainingMode(guard);
}

void AutoGolfMode(const Core::CPUThreadGuard& guard)
{
  switch (mGameBeingPlayed) {
  case GameName::MarioBaseball:
    MSSBCalculateNextGolfer(guard, nextGolferID);
    break;
  case GameName::ToadstoolTour:
    MGTTCalculateNextGolfer(guard, nextGolferID);
    break;
  }
}

// the game stores which team (0 or 1) is batting/fielding; this converts that to the team's port
// returns 0->3 for a human player, and 0xFF for a CPU or an invalid team
static u8 MSSBGetTeamPort(const Core::CPUThreadGuard& guard, u32 aTeam)
{
  u32 team = PowerPC::MMU::HostRead<u32>(guard, aTeam);
  if (team > 1 || PowerPC::MMU::HostRead<u8>(guard, aTeamIsCPU + team) != 0)
    return 0xFF;

  return static_cast<u8>(PowerPC::MMU::HostRead<u32>(guard, aTeamPorts + (4 * team)));
}

void MSSBCalculateNextGolfer(const Core::CPUThreadGuard& guard, int& nextGolfer)
{
  u8 BatterPort = MSSBGetTeamPort(guard, aBattingTeam);
  u8 FielderPort = MSSBGetTeamPort(guard, aFieldingTeam);
  bool isField = PowerPC::MMU::HostRead<u8>(guard, aIsField) == 1;

  RelNumber rel = static_cast<RelNumber>(PowerPC::MMU::HostRead<u16>(guard, aRelNumber));
  if (rel != RelNumber::InGame)
    return;

  // makes the player who paused the golfer. Toy Field pauses without setting aPausingSide
  GameMode gameMode = static_cast<GameMode>(PowerPC::MMU::HostRead<u8>(guard, aGameMode));
  PausingSide pausingSide = static_cast<PausingSide>(PowerPC::MMU::HostRead<u8>(guard, aPausingSide));
  if (PowerPC::MMU::HostRead<u8>(guard, aIsPaused) != 0 && gameMode != GameMode::ToyField &&
      pausingSide == PausingSide::Fielding)
  {
    isField = true;
  }

  // add minigame functionality
  MinigameID minigameId = static_cast<MinigameID>(PowerPC::MMU::HostRead<u8>(guard, aMinigameID));
  if (minigameId == MinigameID::BarrelBatter || minigameId == MinigameID::BobombDerby)
  {
    BatterPort = PowerPC::MMU::HostRead<u8>(guard, aBarrelBatterPort);
    isField = false;
  }
  else if (minigameId == MinigameID::WallBall)
  {
    FielderPort = PowerPC::MMU::HostRead<u8>(guard, aWallBallPort);
    isField = true;
  }

  // evaluate which player should be golfer here
  // some of these values update a frame apart from each other, so wait until we get the same
  // answer two frames in a row. otherwise the golfer can briefly swap to the wrong player
  static int pendingGolfer = -1;
  int candidate = isField ? FielderPort : BatterPort;
  if (candidate == pendingGolfer)
    nextGolfer = candidate;
  pendingGolfer = candidate;
}

void MGTTCalculateNextGolfer(const Core::CPUThreadGuard& guard, int& nextGolfer)
{
  u8 golferIndex = PowerPC::MMU::HostRead<u8>(guard, aCurrentGolfer);
  switch(golferIndex) {
    case 0:
      nextGolfer = PowerPC::MMU::HostRead<u8>(guard, aPlayer1Port);
      break;
    case 1: 
      nextGolfer = PowerPC::MMU::HostRead<u8>(guard, aPlayer2Port);
      break;
    case 2:
      nextGolfer = PowerPC::MMU::HostRead<u8>(guard, aPlayer3Port);
      break;
    case 3:
      nextGolfer = PowerPC::MMU::HostRead<u8>(guard, aPlayer4Port);
      break;
    default:
      break;
  }
}

bool IsGolfMode()
{
  bool out = false;
  if (NetPlay::IsNetPlayRunning())
    out = NetPlay::NetPlayClient::isGolfMode();

  return out;
}

// TODO: add stats for the following: base runner coordinates; ball coords frame before being caught, character coords after diving/jumping/wall jumping
void TrainingMode(const Core::CPUThreadGuard& guard)
{
  // if training mode config is on and not ranked netplay
  // using this feature on ranked can be considered an unfair advantage
  if (!Config::Get(Config::GFX_TRAINING_MODE) || isTagSetActive())
    return;

  if (mGameBeingPlayed == GameName::MarioBaseball)
  {
    // bool isPitchThrown = PowerPC::MMU::HostRead<u8>(0x80895D6C) == 1 ? true : false;
    bool isInGame = PowerPC::MMU::HostRead<u8>(guard, aIsInGame) == 1 ? true : false;
    bool ContactMade = PowerPC::MMU::HostRead<u8>(guard, aContactMade) == 1 ? true : false;

    // Batting Training Mode stats
    if (ContactMade && !previousContactMade)
    {
      u8 BatterPort = MSSBGetTeamPort(guard, aBattingTeam);
      u32 stickDirectionAddr = 0x8089392D + (0x10 * BatterPort);
      int contactQuality =
          static_cast<int>(roundf(PowerPC::MMU::HostRead<float>(guard, aAB_ContactQuality) * 100));
      u16 contactFrame = PowerPC::MMU::HostRead<u16>(guard, aContactFrame);
      u8 typeOfContact_Value = PowerPC::MMU::HostRead<u8>(guard, aTypeOfContact);
      std::string typeOfContact;
      // CPU batters don't have a controller to read
      u8 inputDirection_Value =
          IsHumanPort(BatterPort) ? PowerPC::MMU::HostRead<u8>(guard, stickDirectionAddr) & 0xF : 0;
      std::string inputDirection;
      int chargeUp =
          static_cast<int>(roundf(u32ToFloat(PowerPC::MMU::HostRead<u32>(guard, aChargeUp)) * 100));
      int chargeDown = static_cast<int>(
          roundf(u32ToFloat(PowerPC::MMU::HostRead<u32>(guard, aChargeDown)) * 100));

      float angle = roundf((float)PowerPC::MMU::HostRead<u16>(guard, aBallAngle) * 36000 / 4096) /
                    100;  // 0x400 == 90°, 0x800 == 180°, 0x1000 == 360°

      // convert type of contact to string
      if (typeOfContact_Value == 0)
        typeOfContact = "Sour - Left";
      else if (typeOfContact_Value == 1)
        typeOfContact = "Nice - Left";
      else if (typeOfContact_Value == 2)
        typeOfContact = "Perfect";
      else if (typeOfContact_Value == 3)
        typeOfContact = "Nice - Right";
      else  // typeOfContact_Value == 4
        typeOfContact = "Sour - Right";

      // convert input direction to string
      if (inputDirection_Value == 0)
        inputDirection = "None";
      else if (inputDirection_Value == 1)
        inputDirection = "Left";
      else if (inputDirection_Value == 2)
        inputDirection = "Right";
      else if (inputDirection_Value == 4)
        inputDirection = "Down";
      else if (inputDirection_Value == 8)
        inputDirection = "Up";
      else if (inputDirection_Value == 5)
        inputDirection = "Down/Left";
      else if (inputDirection_Value == 9)
        inputDirection = "Up/Left";
      else if (inputDirection_Value == 6)
        inputDirection = "Down/Right";
      else if (inputDirection_Value == 10)
        inputDirection = "Up/Right";
      else if (inputDirection_Value == 3)
        inputDirection = "Left/Right";
      else if (inputDirection_Value == 12)
        inputDirection = "Up/Down";
      else
        inputDirection = "Unknown";

      int totalCharge;
      chargeUp == 100 ? totalCharge = chargeDown : totalCharge = chargeUp;

      OSD::AddTypedMessage(OSD::MessageType::TrainingModeBatting,
                           fmt::format("Batting Data:                    \n"
                                       "Contact Frame:  {}\n"
                                       "Type of Contact:  {}\n"
                                       "Contact Quality: {}%\n"
                                       "Input Direction:  {}\n"
                                       "Charge Percent:  {}%\n"
                                       "Ball Angle:  {}°",
                                       contactFrame, typeOfContact, contactQuality, inputDirection,
                                       totalCharge, angle),
                           8000);  // message time & color
    }

    // Coordinate data
    if (isInGame)
    {
      float BallPos_X = u32ToFloat(PowerPC::MMU::HostRead<u32>(guard, aBallPosition_X));
      float BallPos_Y = u32ToFloat(PowerPC::MMU::HostRead<u32>(guard, aBallPosition_Y));
      float BallPos_Z = u32ToFloat(PowerPC::MMU::HostRead<u32>(guard, aBallPosition_Z));

      int baseOffset = 0x268 * PowerPC::MMU::HostRead<u8>(
                                   guard, 0x80892801);  // used to get offsed for baseFielderAddr
      u32 baseFielderAddr = 0x8088F368 + baseOffset;    // 0x0 == x; 0x8 == y; 0xc == z

      float FielderPos_X = u32ToFloat(PowerPC::MMU::HostRead<u32>(guard, baseFielderAddr));
      float FielderPos_Y = u32ToFloat(PowerPC::MMU::HostRead<u32>(guard, baseFielderAddr + 0xc));
      float FielderPos_Z = u32ToFloat(PowerPC::MMU::HostRead<u32>(guard, baseFielderAddr + 0x8));

      OSD::AddTypedMessage(OSD::MessageType::TrainingModeCoordinates,
                           fmt::format("Ball Coordinates:                \n"
                                       "X:  {:.1f}\n"
                                       "Y:  {:.1f}\n"
                                       "Z:  {:.1f}\n\n"
                                       "Fielder Coordinates:             \n"
                                       "X:  {:.1f}\n"
                                       "Y:  {:.1f}\n"
                                       "Z:  {:.1f}",
                                       BallPos_X, BallPos_Y, BallPos_Z, FielderPos_X, FielderPos_Y,
                                       FielderPos_Z),
                           200, OSD::Color::CYAN);  // short time cause we don't want this info to linger
    }

    previousContactMade = ContactMade;
  }
  else if (mGameBeingPlayed == GameName::ToadstoolTour)
  {
    float DistanceRemainingToHole = PowerPC::MMU::HostRead<float>(guard, aDistanceRemainingToHole);
    int ShotAccuracy = PowerPC::MMU::HostRead<u32>(guard, aShotAccuracy);
    u32 PowerMeterDistance = PowerPC::MMU::HostRead<u32>(guard, aPowerMeterDistance);
    float CurrentShotAimAngle = PowerPC::MMU::HostRead<float>(guard, aCurrentShotAimAngle);
    float SimLineEndpointX = PowerPC::MMU::HostRead<float>(guard, aSimLineEndpointX);
    float SimLineEndpointZ = PowerPC::MMU::HostRead<float>(guard, aSimLineEndpointZ);
    float SimLineEndpointY = PowerPC::MMU::HostRead<float>(guard, aSimLineEndpointY);
    int PreShotVerticalAdjustment = PowerPC::MMU::HostRead<u32>(guard, aPreShotVerticalAdjustment);
    int PreShotHorizontalAdjustment =
        PowerPC::MMU::HostRead<u32>(guard, aPreShotHorizontalAdjustment);
    int ActiveShotVerticalAdjustment =
        PowerPC::MMU::HostRead<u32>(guard, aActiveShotVerticalAdjustment);
    int ActiveShotHorizontalAdjustment =
        PowerPC::MMU::HostRead<u32>(guard, aActiveShotHorizontalAdjustment);

    OSD::AddTypedMessage(OSD::MessageType::TrainingModeGolfing,
                         fmt::format("Golf Training Mode:                    \n"
                                     "Distance to Hole:  {}\n"
                                     "Shot Aim Angle:  {}\n"
                                     "Vertical Adj:  {} / {}\n"
                                     "Horizontal Adj:  {} / {}\n"
                                     "Shot Accuracy:  {}\n"
                                     "Power Meter Accuracy:  {}\n"
                                     "Ball Sim Aim X:  {}\n"
                                     "Ball Sim Aim Y:  {}\n"
                                     "Ball Sim Aim Z:  {}\n",
                                     DistanceRemainingToHole, CurrentShotAimAngle,
                                     PreShotVerticalAdjustment, ActiveShotVerticalAdjustment,
                                     PreShotHorizontalAdjustment, ActiveShotHorizontalAdjustment,
                                     ShotAccuracy, PowerMeterDistance, SimLineEndpointX,
                                     SimLineEndpointY, SimLineEndpointZ),
                         8000);  // message time & color
  }
}

void DisplayPlayerNames(const Core::CPUThreadGuard& guard)
{
  if (!Config::Get(Config::GFX_SHOW_PLAYER_NAMES))
    return;

  std::string P1 = LocalPlayers::m_local_player_1.GetUsername();
  std::string P2 = LocalPlayers::m_local_player_2.GetUsername();
  std::string P3 = LocalPlayers::m_local_player_3.GetUsername();
  std::string P4 = LocalPlayers::m_local_player_4.GetUsername();
  std::vector<std::string> LocalPlayerList{P1, P2, P3, P4};
  std::array<u32, 4> portColor = {
      {OSD::Color::RED, OSD::Color::BLUE, OSD::Color::YELLOW, OSD::Color::GREEN}};

  switch (mGameBeingPlayed)
  {
  case GameName::MarioBaseball:
  {
    // aHasMatchStarted is only valid memory while the game rel is loaded
    RelNumber rel = static_cast<RelNumber>(PowerPC::MMU::HostRead<u16>(guard, aRelNumber));
    if (rel != RelNumber::InGame || PowerPC::MMU::HostRead<u8>(guard, aHasMatchStarted) == 0)
      break;

    u8 BatterPort = MSSBGetTeamPort(guard, aBattingTeam);
    u8 FielderPort = MSSBGetTeamPort(guard, aFieldingTeam);

    std::string batterName = "";
    std::string fielderName = "";

    // Run using NetPlay Nicknames
    if (NetPlay::IsNetPlayRunning())
    {
      batterName = NetPlay::NetPlayClient::GetNetplayNames(BatterPort);
      fielderName = NetPlay::NetPlayClient::GetNetplayNames(FielderPort);
    }
    // Run using Local Players
    else
    {
      if (IsHumanPort(BatterPort))
        batterName = LocalPlayerList[BatterPort];
      if (IsHumanPort(FielderPort))
        fielderName = LocalPlayerList[FielderPort];
    }

    // check for valid user
    if (batterName != "" && IsHumanPort(BatterPort))
    {
      OSD::AddTypedMessage(OSD::MessageType::CurrentBatter, fmt::format("B: {}", batterName),
                           OSD::Duration::SHORT, portColor[BatterPort]);
    }

    // check for valid user
    if (fielderName != "" && IsHumanPort(FielderPort))
    {
      OSD::AddTypedMessage(OSD::MessageType::CurrentFielder,
                           fmt::format("F: {}", fielderName), OSD::Duration::SHORT,
                           portColor[FielderPort]);
    }

    break;
  }
  case GameName::ToadstoolTour:
  {
    if (PowerPC::MMU::HostRead<u8>(guard, aIsGolfMatch) == 0)
      break;

    u8 GolferPort = PowerPC::MMU::HostRead<u8>(guard, aCurrentGolfer);
    switch (GolferPort)
    {
    case 0:
      GolferPort = PowerPC::MMU::HostRead<u8>(guard, aPlayer1Port);
      break;
    case 1:
      GolferPort = PowerPC::MMU::HostRead<u8>(guard, aPlayer2Port);
      break;
    case 2:
      GolferPort = PowerPC::MMU::HostRead<u8>(guard, aPlayer3Port);
      break;
    case 3:
      GolferPort = PowerPC::MMU::HostRead<u8>(guard, aPlayer4Port);
      break;
    default:
      break;
    }
    std::string GolferName = "";

    if (NetPlay::IsNetPlayRunning())
    {
      GolferName = NetPlay::NetPlayClient::GetNetplayNames(GolferPort);
    }
    else if (IsHumanPort(GolferPort))
    {
      GolferName = LocalPlayerList[GolferPort];
    }

    // check for valid user
    if (GolferName != "")
    {
      OSD::AddTypedMessage(OSD::MessageType::CurrentBatter, fmt::format("Golfer: {}", GolferName),
                           OSD::Duration::SHORT, portColor[GolferPort]);
    }
    break;
  }
  }
}

void RunDraftTimer(const Core::CPUThreadGuard& guard)
{
  u8 scene = PowerPC::MMU::HostRead<u8>(guard, aSceneId);

  if (scene < 0x9)
    draftTimer = 0;

  else if (scene < 0xC) // pause clock after draft
  {
    draftTimer++;
    u32 draftMinutes = draftTimer / 60;
    u32 draftSeconds = draftTimer % 60;
    if (Config::Get(Config::GFX_DRAFT_TIMER))
    {
      if (draftSeconds >= 10)
      {
        OSD::AddTypedMessage(OSD::MessageType::DraftTimer,
                             fmt::format("Draft:  {}:{}", draftMinutes, draftSeconds), 2000);
      }
      else
      {
        OSD::AddTypedMessage(OSD::MessageType::DraftTimer,
                             fmt::format("Draft:  {}:0{}", draftMinutes, draftSeconds), 2000);
      }
    }
  }
}

void MSBQuickMatchBattingOrderMsg(const Core::CPUThreadGuard& guard, MSBQuickMatchGameState& state)
{
  // Validate state has been initialized
  if (!state.firstBatter.has_value())
  {
    INFO_LOG_FMT(COMMON, "State.firstBatter doesn't have value - no message");
    return;
  }

  // make batting order message if not in-game
  RelNumber rel = static_cast<RelNumber>(PowerPC::MMU::HostRead<u16>(guard, aRelNumber));
  if (rel == RelNumber::MainMenu)
  {
    // create message
    OSD::AddTypedMessage
    (
      OSD::MessageType::QuickMatchBattingOrder,
      fmt::format
      (
        "Quick Match Setup V2\n"
        "The match will load to 1 pitch before the crash/desync.\n"
        "Everything will be set automatically."
      ), 
      OSD::Duration::NORMAL,
      OSD::Color::BLUE
    );
  }
}

// rounds to 2 decimal places
float u32ToFloat(u32 value)
{
  union{
    u32 num;
    float fnum;
  } float_converter;
  
  float_converter.num = value;
  return float_converter.fnum;
}

void SetAvgPing(const Core::CPUThreadGuard& guard)
{
  if (!NetPlay::IsNetPlayRunning())
    return;

  // only average the ping while the stat tracker is recording a game
  bool inGame = s_stat_tracker && s_stat_tracker->isGameInProgress();
  if (!inGame) {
    avgPing = 0;
    nPing = 0;
    nLagSpikes = 0;
    previousPing = 50;
    return;
  }
  int currentPing = NetPlay::NetPlayClient::sGetPlayersMaxPing();
  nPing += 1;
  avgPing = ((avgPing * (nPing - 1)) + currentPing) / nPing;

  // "Lag Spike" definition; currently just checks if ping is more than 150
  // should probably make a better definition in the future
  if (currentPing >= avgPing * 2 && currentPing >= 40 && previousPing <= avgPing * 1.2) {
    nLagSpikes += 1;
  }
  previousPing = currentPing;

  // tell the stat tracker what the new avg ping is
  if (s_stat_tracker)
  {
    s_stat_tracker->setAvgPing(avgPing);
    s_stat_tracker->setLagSpikes(nLagSpikes);
  }
}

void SetNetplayerUserInfo()
{
  // tell the stat tracker who the players are
  if (s_stat_tracker)
  {
    s_stat_tracker->setNetplayerUserInfo(NetPlay::NetPlayClient::getNetplayerUserInfo());
  }
  else {
    s_stat_tracker = std::make_unique<StatTracker>();
    s_stat_tracker->init();
    s_stat_tracker->setNetplayerUserInfo(NetPlay::NetPlayClient::getNetplayerUserInfo());
  }
}


void SetNetplayGameID(u64 gameID)
{
  if (!s_stat_tracker)
  {
    s_stat_tracker = std::make_unique<StatTracker>();
    s_stat_tracker->init();
  }

  s_stat_tracker->setNetplayGameID(gameID);
}

std::optional<TagSet> GetActiveTagSet(bool netplay)
{
  return netplay ? tagset_netplay : tagset_local;
}

void SetTagSet(std::optional<TagSet> tagset, bool netplay)
{
  if (netplay)
    tagset_netplay = tagset;
  else
    tagset_local = tagset;

  if (!s_stat_tracker)
  {
    s_stat_tracker = std::make_unique<StatTracker>();
    s_stat_tracker->init();
  }

  if (tagset.has_value())
  {
    s_stat_tracker->setTagSetId(std::move(tagset.value()), netplay);
  }
  else
  {
    s_stat_tracker->clearTagSetId(netplay);
  }
}

bool isTagSetActive(std::optional<bool> netplay)
{
  if (!GameSupportsTagSets())
    return false;

  if (!netplay.has_value())
    netplay = NetPlay::IsNetPlayRunning();

  bool isActive = false;
  if (netplay.value())
    isActive = tagset_netplay.has_value();
  else
    isActive = tagset_local.has_value();
  return isActive;
}

bool isNetplay()
{
  return NetPlay::IsNetPlayRunning();
}

std::optional<std::vector<std::string>> GetTagSetGeckoString()
{
  if (!GameSupportsTagSets())
    return std::nullopt;

  std::optional<TagSet> tagset_active = GetActiveTagSet(NetPlay::IsNetPlayRunning());

  if (!tagset_active.has_value())
    return std::nullopt;

  return tagset_active.value().gecko_codes_string();
}

std::vector<int> GetTagSetGeckoVersionIds()
{
  if (!isTagSetActive())
    return {};

  return GetActiveTagSet(NetPlay::IsNetPlayRunning()).value().gecko_code_version_ids();
}

void SetRunningGameHash(std::optional<DiscIO::RioGameHash> hash, bool checked_on_boot)
{
  std::lock_guard lk(s_running_game_hash_mutex);
  s_running_game_was_checked = checked_on_boot;
  s_running_game_hash = std::move(hash);
}

std::optional<DiscIO::RioGameHash> GetRunningGameHash()
{
  std::lock_guard lk(s_running_game_hash_mutex);
  return s_running_game_hash;
}

bool IsRunningOriginalGame()
{
  std::lock_guard lk(s_running_game_hash_mutex);
  return s_running_game_was_checked && s_running_game_hash && s_running_game_hash->IsVanilla();
}

bool GameSupportsTagSets()
{
  if (mGameBeingPlayed == GameName::MarioBaseball)
    return true;
  else
    return false;
}

int GetNextGolferID()
{
  return nextGolferID;
}

bool IsHumanPort(int port)
{
  return port >= 0 && port < 4;
}

}  // namespace Core
