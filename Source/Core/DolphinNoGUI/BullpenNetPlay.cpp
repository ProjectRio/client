// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinNoGUI/BullpenNetPlay.h"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <map>
#include <mutex>
#include <optional>
#include <thread>
#include <utility>
#include <vector>

#include "Common/Config/Config.h"
#include "Common/TagSet.h"
#include "Core/Boot/Boot.h"
#include "Core/Bullpen.h"
#include "Core/Config/NetplaySettings.h"
#include "Core/Core.h"
#include "Core/LocalPlayers.h"
#include "Core/NetPlayClient.h"
#include "Core/NetPlayServer.h"
#include "Core/SyncIdentifier.h"
#include "UICommon/GameFile.h"

namespace BullpenNetPlay
{
namespace
{
void Say(const std::string& what)
{
  std::printf("Netplay: %s\n", what.c_str());
  std::fflush(stdout);
}

// What the client's netplay window does, without the window
class Lobby final : public NetPlay::NetPlayUI
{
public:
  explicit Lobby(Options options)
      : m_options(std::move(options)),
        m_game(std::make_shared<const UICommon::GameFile>(m_options.game_path))
  {
  }

  void BootGame(const std::string& filename,
                std::unique_ptr<BootSessionData> boot_session_data) override
  {
    m_boot = BootParameters::GenerateFromFile(filename, std::move(*boot_session_data));
  }
  void StopGame() override { End(); }
  bool IsHosting() const override { return m_options.host; }
  void Update() override {}
  void AppendChat(const std::string& msg) override { Say(msg); }

  void OnMsgChangeGame(const NetPlay::SyncIdentifier&, const std::string&) override {}
  void OnMsgChangeGBARom(int, const NetPlay::GBAConfig&) override {}
  void OnMsgStartGame() override { m_start = true; }
  void OnMsgStopGame() override { End(); }
  void OnMsgPowerButton() override {}
  void OnPlayerConnect(const std::string& player) override { Say(player + " joined"); }
  void OnPlayerDisconnect(const std::string& player) override { Say(player + " left"); }
  void OnPadMappingChanged() override {}
  void OnPadBufferChanged(u32) override {}
  void OnHostInputAuthorityChanged(bool) override {}
  void OnDesync(u32 frame, const std::string& player) override
  {
    Say("desync at " + std::to_string(frame) + " with " + player);
  }
  void OnConnectionLost() override
  {
    Say("connection lost");
    End();
  }
  void OnConnectionError(const std::string& message) override { Say(message); }
  void OnTraversalError(Common::TraversalClient::FailureReason) override {}
  void OnTraversalStateChanged(Common::TraversalClient::State) override {}
  void OnGameStartAborted() override { Say("the start was aborted"); }
  void OnGolferChanged(bool, const std::string& golfer) override
  {
    Say(golfer.empty() ? "changing golfer" : golfer + " is the golfer");
  }
  void OnGameMode(std::string mode, std::string, std::vector<std::string> rules) override
  {
    Say("game mode " + mode);
    for (const std::string& rule : rules)
      Say("  " + rule);
  }
  void StartingMsg(bool) override {}
  void OnCoinFlipResult(int) override {}
  void OnNightResult(bool) override {}
  void OnDisableReplaysResult(bool) override {}
  void OnFastResetFromHUDResult(int result) override
  {
    if (result != 1)  // "off", which every player is told on joining
      m_fast_reset = result;
  }
  void OnActiveGeckoCodes(std::string) override {}
  void OnRandomStadiumResult(int) override {}
  void OnCourseResult(std::string) override {}
  void OnQuickMatchChanged(const NetPlay::QuickMatch& match) override
  {
    std::lock_guard lk(m_quick_match_mutex);
    m_quick_match = match;
  }
  bool IsSpectating() override { return false; }
  void SetSpectating(bool) override {}
  void OnTtlDetermined(u8) override {}
  bool IsRecording() override { return false; }

  std::shared_ptr<const UICommon::GameFile>
  FindGameFile(const NetPlay::SyncIdentifier& sync_identifier,
               NetPlay::SyncIdentifierComparison* found) override
  {
    const auto same = m_game->IsValid() ? m_game->CompareSyncIdentifier(sync_identifier) :
                                          NetPlay::SyncIdentifierComparison::DifferentGame;
    if (found)
      *found = same;
    return same == NetPlay::SyncIdentifierComparison::SameGame ? m_game : nullptr;
  }
  std::string FindGBARomPath(const std::array<u8, 20>&, std::string_view, int) override
  {
    return {};
  }
  void ShowGameDigestDialog(const std::string&) override {}
  void SetGameDigestProgress(int, int) override {}
  void SetGameDigestResult(int, const std::string&) override {}
  void AbortGameDigest() override {}
  void OnIndexAdded(bool, std::string) override {}
  void OnIndexRefreshFailed(std::string) override {}
  void ShowChunkedProgressDialog(const std::string&, u64, const std::vector<int>&) override {}
  void HideChunkedProgressDialog() override {}
  void SetChunkedProgress(int, u64) override {}
  void SetHostWiiSyncData(std::vector<u64>, std::string) override {}

  Options m_options;
  std::shared_ptr<const UICommon::GameFile> m_game;
  std::unique_ptr<BootParameters> m_boot;
  std::atomic<bool> m_start = false;
  std::atomic<bool> m_playing = false;
  std::mutex m_quick_match_mutex;
  std::optional<NetPlay::QuickMatch> m_quick_match;  // as the server last sent it
  std::atomic<int> m_fast_reset = -1;  // OnFastResetFromHUDResult's code: 0 is ready

private:
  void End()
  {
    if (m_playing.exchange(false) && m_options.on_end)
      m_options.on_end();
  }
};

std::unique_ptr<Lobby> s_lobby;
std::unique_ptr<NetPlay::NetPlayServer> s_server;
std::unique_ptr<NetPlay::NetPlayClient> s_client;
LocalPlayers::LocalPlayers::Player s_player;
std::map<int, Tag::TagSet> s_tag_sets;

std::optional<Bullpen::QuickMatch> s_quick_match;

// What a player does in the lobby's Quick Match box: picks their roster, then presses Ready
void PlayQuickMatchLobby()
{
  if (!s_quick_match)
    return;
  std::lock_guard lk(s_lobby->m_quick_match_mutex);
  if (!s_lobby->m_quick_match || !s_lobby->m_quick_match->IsEnabled() ||
      s_lobby->m_quick_match->IsLocked())
  {
    return;
  }
  const NetPlay::QuickMatch& match = *s_lobby->m_quick_match;
  for (u8 i = 0; i < NetPlay::QuickMatch::NUM_SIDES; i++)
  {
    const auto& side = match.GetSide(i);
    if (side.pid == 0 || side.pid != s_client->GetLocalPlayerId())
      continue;
    if (!side.roster)
      s_client->SendQuickMatchRoster(i,
                                     NetPlay::GetQuickMatchRosterJson(s_quick_match->rosters[i]));
    else if (!side.ready)
      s_client->SendQuickMatchReady(i, match.GetRevision(), true);
  }
}

using Clock = std::chrono::steady_clock;

// Runs the lobby until `done`, or false once time is up
template <typename Done>
bool Wait(Clock::time_point deadline, const char* what, Done done)
{
  while (!done())
  {
    if (Clock::now() > deadline)
    {
      fprintf(stderr, "Bullpen: netplay gave up waiting for %s\n", what);
      return false;
    }
    Core::HostDispatchJobs();
    if (s_client)
      PlayQuickMatchLobby();
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
  }
  return true;
}
}  // namespace

std::unique_ptr<BootParameters> Join(Options options)
{
  const auto deadline = Clock::now() + std::chrono::seconds(60);
  // Normally there are no memory cards to send
  Config::SetCurrent(Config::NETPLAY_SAVEDATA_LOAD, std::getenv("BULLPEN_NET_SAVES") != nullptr);
  Config::SetCurrent(Config::NETPLAY_NETWORK_MODE,
                     std::string{options.golf ? "golf" : "fixeddelay"});

  s_lobby = std::make_unique<Lobby>(std::move(options));
  const Options& o = s_lobby->m_options;
  s_player.username = o.player_name;
  s_player.userid = "bullpen-" + o.player_name;
  if (!o.quick_match_path.empty())
  {
    s_quick_match = Bullpen::LoadQuickMatch(o.quick_match_path);
    if (!s_quick_match)
      return nullptr;
  }
  // The game mode given with --bullpen-tag-set, as this player's client got it from Rio Web
  const std::optional<Tag::TagSet> game_mode = Core::GetActiveTagSet(false);
  if (game_mode)
    s_tag_sets[game_mode->id] = *game_mode;

  if (o.host)
  {
    s_server = std::make_unique<NetPlay::NetPlayServer>(o.port, false, s_lobby.get(),
                                                        NetPlay::NetTraversalConfig{});
    if (!s_server->is_connected)
    {
      fprintf(stderr, "Bullpen: netplay can't listen on port %u\n", o.port);
      return nullptr;
    }
    s_server->SetHostInputAuthority(o.golf);
    s_server->AdjustPadBufferSize(0);  // the least Rio allows, which is 8: four frames
    s_server->SetTagSet(game_mode);
    s_server->ChangeGame(s_lobby->m_game->GetSyncIdentifier(), "Mario Superstar Baseball");
  }

  // The host may still be starting
  const bool joined = Wait(deadline, "the host", [&] {
    s_client.reset();
    s_client = std::make_unique<NetPlay::NetPlayClient>("127.0.0.1", o.port, s_lobby.get(),
                                                        NetPlay::NetTraversalConfig{}, &s_player,
                                                        &s_tag_sets);
    return s_client->IsConnected();
  });
  if (!joined)
    return nullptr;

  if (o.host)
  {
    // The first to join is the host and player 1, so nobody else should try before this
    Say("hosting");
    if (!Wait(deadline, "the other player", [] {
          return s_client->GetPlayers().size() == 2 && s_client->DoAllPlayersHaveGame() &&
                 s_server->GetPadMapping()[0] != 0 && s_server->GetPadMapping()[1] != 0;
        }))
      return nullptr;
    s_server->AdjustReplays(o.no_replays);
    if (o.from_hud)
    {
      s_server->AdjustFastResetFromHUD(true);
      if (!Wait(deadline, "Fast Reset", [] { return s_lobby->m_fast_reset >= 0; }))
        return nullptr;
      if (s_lobby->m_fast_reset != 0)
      {
        fprintf(stderr, "Bullpen: netplay can't Fast Reset from the HUD (result %d)\n",
                s_lobby->m_fast_reset.load());
        return nullptr;
      }
    }
    if (s_quick_match)
    {
      s_server->SetQuickMatchEnabled(true);
      s_server->SetQuickMatchSettings(s_quick_match->settings);
      if (!Wait(deadline, "Quick Match to be ready", [] {
            std::lock_guard lk(s_lobby->m_quick_match_mutex);
            return s_lobby->m_quick_match && s_lobby->m_quick_match->IsEnabled() &&
                   s_lobby->m_quick_match->GetProblem().empty();
          }))
      {
        std::lock_guard lk(s_lobby->m_quick_match_mutex);
        fprintf(stderr, "Bullpen: %s\n",
                s_lobby->m_quick_match ? s_lobby->m_quick_match->GetProblem().c_str() :
                                         "the server never sent a Quick Match");
        return nullptr;
      }
    }
    // Refused while a sync is finishing, so ask until it's taken
    if (!Wait(deadline, "the game to start", [] { return s_server->RequestStartGame(); }))
      return nullptr;
  }

  if (!Wait(deadline, "the host to start the game", [] { return s_lobby->m_start.load(); }))
    return nullptr;
  s_client->StartGame(s_lobby->m_options.game_path);
  if (!s_lobby->m_boot)
    fprintf(stderr, "Bullpen: netplay had nothing to boot\n");
  s_lobby->m_playing = true;
  return std::move(s_lobby->m_boot);
}

void Stop()
{
  if (s_client)
    s_client->InvokeStop();
}

void Shutdown()
{
  if (s_client)
    NetPlay::NetPlay_Disable();
  s_client.reset();
  s_server.reset();
  s_lobby.reset();
}
}  // namespace BullpenNetPlay
