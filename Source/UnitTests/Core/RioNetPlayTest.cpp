// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

// Project Rio's additions to netplay, tested with a real server on this computer. Nothing here
// contacts the Rio server: the clients skip the account check.

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

#include <enet/enet.h>
#include <gtest/gtest.h>

#include "Common/CommonTypes.h"
#include "Common/Config/Config.h"
#include "Common/ENet.h"
#include "Common/FileUtil.h"
#include "Common/TagSet.h"
#include "Common/Version.h"
#include "Core/Boot/Boot.h"
#include "Core/Config/NetplaySettings.h"
#include "Core/GeckoCodeConfig.h"
#include "Core/LocalPlayers.h"
#include "Core/MSB_Roster.h"
#include "Core/NetPlayClient.h"
#include "Core/NetPlayProto.h"
#include "Core/NetPlayQuickMatch.h"
#include "Core/NetPlayServer.h"
#include "Core/RioFunctions.h"
#include "Core/RioGeckoCodes.h"
#include "Core/SyncIdentifier.h"
#include "UICommon/GameFile.h"

namespace
{
using NetPlay::MessageID;
using NetPlay::NetPacket;
using RioPlayer = LocalPlayers::LocalPlayers::Player;
using TagSets = std::map<int, Tag::TagSet>;

constexpr auto TIMEOUT = std::chrono::seconds{5};
constexpr int RIO_TAG_SET = 42;

bool WaitUntil(const std::function<bool()>& condition)
{
  const auto end = std::chrono::steady_clock::now() + TIMEOUT;
  while (!condition())
  {
    if (std::chrono::steady_clock::now() > end)
      return false;
    std::this_thread::sleep_for(std::chrono::milliseconds{5});
  }
  return true;
}

// Writes down what the netplay window would show, e.g. "night 1"
class RecordingUI final : public NetPlay::NetPlayUI
{
public:
  bool Saw(const std::string& event) const
  {
    std::lock_guard lk(m_mutex);
    return std::ranges::find(m_events, event) != m_events.end();
  }
  bool WaitFor(const std::string& event) const
  {
    return WaitUntil([&] { return Saw(event); });
  }
  void Clear()
  {
    std::lock_guard lk(m_mutex);
    m_events.clear();
  }

  void AppendChat(const std::string& msg) override { Add("chat " + msg); }
  void OnPlayerConnect(const std::string& player) override { Add("joined " + player); }
  void OnPlayerDisconnect(const std::string& player) override { Add("left " + player); }
  void OnPadMappingChanged() override { Add("pads changed"); }
  void OnPadBufferChanged(u32 buffer) override { Add("buffer " + std::to_string(buffer)); }
  void OnDesync(u32, const std::string&) override { Add("desync"); }
  void OnConnectionError(const std::string& message) override { Add("error " + message); }
  void OnGameMode(std::string mode, std::string, std::vector<std::string>) override
  {
    Add("mode " + mode);
  }
  void OnCoinFlipResult(int coin) override { Add("coin " + std::to_string(coin)); }
  void OnNightResult(bool night) override { Add("night " + std::to_string(night)); }
  void OnDisableReplaysResult(bool disable) override { Add("replays " + std::to_string(disable)); }
  void OnFastResetFromHUDResult(int result) override { Add("reset " + std::to_string(result)); }
  // E.g. "quick match 1: Away ready, -"
  void OnQuickMatchChanged(const NetPlay::QuickMatch& match) override
  {
    std::string event = "quick match " + std::to_string(match.IsEnabled()) + ":";
    for (size_t i = 0; i < NetPlay::QuickMatch::NUM_SIDES; i++)
    {
      const NetPlay::QuickMatch::Side& side = match.GetSide(i);
      event += (i == 0 ? " " : ", ") + (side.roster ? side.roster->name : std::string("-"));
      if (side.ready)
        event += " ready";
    }
    m_quick_match_revision = match.GetRevision();
    Add(event);
  }
  u32 GetQuickMatchRevision() const { return m_quick_match_revision; }
  void OnActiveGeckoCodes(std::string code) override { Add("code " + code); }
  void OnRandomStadiumResult(int stadium) override { Add("stadium " + std::to_string(stadium)); }
  void OnCourseResult(std::string message) override { Add("course " + message); }
  void SetSpectating(bool spectating) override { Add("spectating " + std::to_string(spectating)); }

  bool IsHosting() const override { return false; }
  bool IsRecording() override { return false; }
  std::shared_ptr<const UICommon::GameFile>
  FindGameFile(const NetPlay::SyncIdentifier&, NetPlay::SyncIdentifierComparison* found) override
  {
    if (found)
      *found = NetPlay::SyncIdentifierComparison::DifferentGame;
    return nullptr;
  }
  std::string FindGBARomPath(const std::array<u8, 20>&, std::string_view, int) override
  {
    return {};
  }

  void BootGame(const std::string&, std::unique_ptr<BootSessionData>) override {}
  void StopGame() override {}
  void Update() override {}
  void OnMsgChangeGame(const NetPlay::SyncIdentifier&, const std::string&) override {}
  void OnMsgChangeGBARom(int, const NetPlay::GBAConfig&) override {}
  void OnMsgStartGame() override {}
  void OnMsgStopGame() override {}
  void OnMsgPowerButton() override {}
  void OnHostInputAuthorityChanged(bool) override {}
  void OnConnectionLost() override {}
  void OnTraversalError(Common::TraversalClient::FailureReason) override {}
  void OnTraversalStateChanged(Common::TraversalClient::State) override {}
  void OnGameStartAborted() override {}
  void OnGolferChanged(bool, const std::string&) override {}
  void StartingMsg(bool) override {}
  void OnTtlDetermined(u8) override {}
  void ShowGameDigestDialog(const std::string&) override {}
  void SetGameDigestProgress(int, int) override {}
  void SetGameDigestResult(int, const std::string&) override {}
  void AbortGameDigest() override {}
  void OnIndexAdded(bool, std::string) override {}
  void OnIndexRefreshFailed(std::string) override {}
  void ShowChunkedProgressDialog(const std::string&, u64, std::span<const int>) override {}
  void HideChunkedProgressDialog() override {}
  void SetChunkedProgress(int, u64) override {}
  void SetHostWiiSyncData(std::vector<u64>, std::string) override {}

private:
  void Add(std::string event)
  {
    std::lock_guard lk(m_mutex);
    m_events.push_back(std::move(event));
  }

  mutable std::mutex m_mutex;
  std::vector<std::string> m_events;
  std::atomic<u32> m_quick_match_revision = 0;
};

// A roster as the lobby sends it
std::string MakeRosterJson(const std::string& name)
{
  MSBRoster::Roster roster;
  roster.name = name;
  for (u8 i = 0; i < MSBRoster::PLAYERS_PER_ROSTER; i++)
  {
    MSBRoster::Player& player = roster.players[i];
    player.char_id = i;
    player.fielding_position = i;
    player.batting_hand = 0;
    player.fielding_hand = 0;
  }
  roster.players[0].captain = true;
  return NetPlay::GetQuickMatchRosterJson(roster);
}

// Rio's own client, without the account check
class TestClient final : public NetPlay::NetPlayClient
{
public:
  TestClient(u16 port, RecordingUI* ui, RioPlayer player, TagSets* tag_sets)
      : NetPlayClient(ui, &player, tag_sets)
  {
    ConnectToHost("127.0.0.1", port, NetPlay::NetTraversalConfig{});
  }
};

// A client that sends exactly the packets a test gives it, like another player's modified one could
class RawClient
{
public:
  RawClient(u16 port, const std::string& name,
            const std::string& version = Common::GetScmRevGitStr())
  {
    m_host = enet_host_create(nullptr, 1, NetPlay::CHANNEL_COUNT, 0, 0);
    ENetAddress address;
    enet_address_set_host(&address, "127.0.0.1");
    address.port = port;
    m_peer = enet_host_connect(m_host, &address, NetPlay::CHANNEL_COUNT, 0);

    ENetEvent event;
    if (enet_host_service(m_host, &event, 5000) <= 0 || event.type != ENET_EVENT_TYPE_CONNECT)
      return;

    NetPacket packet;
    packet << version << std::string("test build") << name << "key of " + name;
    Send(packet);

    // the reply is the only packet without a message id
    Receive([](NetPacket&) { return true; });
    if (m_last.has_value())
    {
      m_error.emplace();
      *m_last >> *m_error;
      *m_last >> pid;
    }
  }
  ~RawClient()
  {
    if (m_peer)
      enet_peer_disconnect_now(m_peer, 0);
    if (m_host)
      enet_host_destroy(m_host);
  }
  RawClient(const RawClient&) = delete;
  RawClient& operator=(const RawClient&) = delete;

  std::optional<NetPlay::ConnectionError> GetError() const { return m_error; }

  void Send(const NetPacket& packet)
  {
    Common::ENet::SendPacket(m_peer, packet, NetPlay::DEFAULT_CHANNEL);
    enet_host_flush(m_host);
  }

  // Skips to the next message with this id. Empty if it doesn't arrive in time.
  std::optional<NetPacket> WaitFor(MessageID id, std::chrono::milliseconds timeout = TIMEOUT)
  {
    Receive(
        [id](NetPacket& packet) {
          MessageID received{};
          packet >> received;
          return received == id;
        },
        timeout);
    return std::move(m_last);
  }

  // Everything this client sent before has been handled once the server answers this
  void WaitForServer()
  {
    NetPacket packet;
    packet << MessageID::CoinFlip << 77;
    Send(packet);
    for (int coin = 0; coin != 77;)
    {
      auto answer = WaitFor(MessageID::CoinFlip);
      ASSERT_TRUE(answer.has_value());
      *answer >> coin;
    }
  }

  // Whether a message with this id came in before the server had handled everything sent so far
  bool GotBeforeServerAnswered(MessageID id)
  {
    NetPacket packet;
    packet << MessageID::CoinFlip << 78;
    Send(packet);

    bool got = false;
    Receive([&](NetPacket& received_packet) {
      MessageID received{};
      received_packet >> received;
      if (received == id)
        got = true;
      int coin = 0;
      if (received == MessageID::CoinFlip)
        received_packet >> coin;
      return coin == 78;
    });
    EXPECT_TRUE(m_last.has_value());
    return got;
  }

  NetPlay::PlayerId pid{};

private:
  void Receive(const std::function<bool(NetPacket&)>& accept,
               std::chrono::milliseconds timeout = TIMEOUT)
  {
    m_last.reset();
    const auto end = std::chrono::steady_clock::now() + timeout;
    while (std::chrono::steady_clock::now() < end)
    {
      ENetEvent event;
      if (enet_host_service(m_host, &event, 10) <= 0 || event.type != ENET_EVENT_TYPE_RECEIVE)
        continue;

      NetPacket packet;
      packet.append({event.packet->data, event.packet->dataLength});
      enet_packet_destroy(event.packet);
      if (accept(packet))
      {
        m_last = std::move(packet);
        return;
      }
    }
  }

  ENetHost* m_host = nullptr;
  ENetPeer* m_peer = nullptr;
  std::optional<NetPlay::ConnectionError> m_error;
  std::optional<NetPacket> m_last;
};

NetPacket HUDReport(bool valid, const std::string& game_id, u32 event_order,
                     const std::string& event_num, const std::string& json)
{
  NetPacket packet;
  packet << MessageID::FastResetHUDReport << valid << game_id << event_order << event_num << json;
  return packet;
}

struct SelectedHUD
{
  bool found = false;
  std::string player;
  std::string event_num;
  std::string json;
};

std::optional<SelectedHUD> WaitForSelectedHUD(RawClient& client)
{
  auto packet = client.WaitFor(MessageID::FastResetHUDSelected);
  if (!packet)
    return std::nullopt;
  SelectedHUD hud;
  *packet >> hud.found;
  if (hud.found)
    *packet >> hud.player >> hud.event_num >> hud.json;
  return hud;
}

class RioNetPlayTest : public testing::Test
{
protected:
  void SetUp() override
  {
    Config::Init();
    // Never list a test lobby
    Config::SetCurrent(Config::NETPLAY_USE_INDEX, false);
    // The host looks for newer codes when someone joins a lobby with a game mode
    Gecko::SetFetchingAllowed(false);

    m_hud_folder = File::CreateTempDir();
    m_old_hud_folder = File::GetUserPath(D_HUDFILES_IDX);
    File::SetUserPath(D_HUDFILES_IDX, m_hud_folder + "/");

    Tag::Tag tag;
    tag.id = 1;
    tag.name = "Test Rule";
    tag.type = "Component";
    const Tag::GeckoCode code{7, 70, "Test Code", "v1", "00000000 00000000"};
    m_tag_sets.emplace(RIO_TAG_SET, Tag::TagSet(RIO_TAG_SET, "Test Mode", {tag}, {code}));

    m_server = std::make_unique<NetPlay::NetPlayServer>(0, false, &m_server_ui,
                                                        NetPlay::NetTraversalConfig{});
    ASSERT_TRUE(m_server->is_connected);
  }

  void TearDown() override
  {
    m_server.reset();
    Core::SetTagSet(std::nullopt, true);
    Gecko::resetNetplayGameOptions();
    Gecko::SetFetchingAllowed(true);
    File::SetUserPath(D_HUDFILES_IDX, m_old_hud_folder);
    File::DeleteDirRecursively(m_hud_folder);
    Config::Shutdown();
  }

  std::unique_ptr<TestClient> Join(const std::string& name, RecordingUI* ui)
  {
    RioPlayer player;
    player.username = name;
    player.userid = "key of " + name;
    return std::make_unique<TestClient>(m_server->GetPort(), ui, player, &m_tag_sets);
  }

  RecordingUI m_server_ui;
  TagSets m_tag_sets;
  std::unique_ptr<NetPlay::NetPlayServer> m_server;

private:
  std::string m_hud_folder;
  std::string m_old_hud_folder;
};
}  // namespace

TEST_F(RioNetPlayTest, OtherVersionsCannotJoin)
{
  RawClient other(m_server->GetPort(), "Other", "0000000000000000000000000000000000000000");
  EXPECT_EQ(other.GetError(), NetPlay::ConnectionError::VersionMismatch);

  RawClient same(m_server->GetPort(), "Same");
  EXPECT_EQ(same.GetError(), NetPlay::ConnectionError::NoError);
}

TEST_F(RioNetPlayTest, PlayersGetEachOthersRioKey)
{
  RecordingUI host_ui;
  RecordingUI guest_ui;
  const auto host = Join("Host", &host_ui);
  ASSERT_TRUE(host->IsConnected());
  const auto guest = Join("Guest", &guest_ui);
  ASSERT_TRUE(guest->IsConnected());

  for (NetPlay::NetPlayClient* client : {host.get(), guest.get()})
  {
    ASSERT_TRUE(WaitUntil([&] { return client->GetPlayers().size() == 2; }));
    for (const NetPlay::Player* player : client->GetPlayers())
    {
      EXPECT_EQ(player->riokey, "key of " + player->name);
      EXPECT_EQ(player->revision, Common::GetNetplayDolphinVer());
    }
  }

  // what the stat tracker asks for
  ASSERT_TRUE(WaitUntil([&] { return guest->PortHasPlayerAssigned(1); }));
  NetPlay::NetPlay_Enable(guest.get());
  EXPECT_FALSE(NetPlay::NetPlayClient::sIsHost());
  auto users = NetPlay::NetPlayClient::getNetplayerUserInfo();
  EXPECT_EQ(users[1].username, "Host");
  EXPECT_EQ(users[1].userid, "key of Host");
  EXPECT_EQ(users[2].username, "Guest");
  EXPECT_EQ(users[2].userid, "key of Guest");
  NetPlay::NetPlay_Disable();
}

TEST_F(RioNetPlayTest, StatTrackerCanAskWithoutAClient)
{
  EXPECT_FALSE(NetPlay::NetPlayClient::sIsHost());
  EXPECT_FALSE(NetPlay::NetPlayClient::isGolfMode());
  EXPECT_EQ(NetPlay::NetPlayClient::sGetPlayersMaxPing(), 0u);
  EXPECT_TRUE(NetPlay::NetPlayClient::getNetplayerUserInfo().empty());
  EXPECT_FALSE(NetPlay::NetPlay_IsDesyncDetected());
  NetPlay::NetPlayClient::SendChecksum(3, 2000, 1);
  NetPlay::NetPlayClient::SendGameID(5);
}

TEST_F(RioNetPlayTest, NewPlayersGetTheHostsOptions)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  ASSERT_TRUE(host_ui.WaitFor("mode none"));
  m_server->SetTagSet(m_tag_sets.at(RIO_TAG_SET));
  m_server->AdjustNightStadium(true);
  m_server->AdjustReplays(true);
  EXPECT_TRUE(host_ui.WaitFor("mode Test Mode"));
  EXPECT_TRUE(host_ui.WaitFor("night 1"));
  EXPECT_TRUE(host_ui.WaitFor("replays 1"));

  RecordingUI guest_ui;
  const auto guest = Join("Guest", &guest_ui);
  EXPECT_TRUE(guest_ui.WaitFor("mode Test Mode"));
  EXPECT_TRUE(guest_ui.WaitFor("night 1"));
  EXPECT_TRUE(guest_ui.WaitFor("replays 1"));
  EXPECT_TRUE(guest_ui.WaitFor("reset 1"));
  EXPECT_TRUE(guest->IsGameModeActive());
  ASSERT_TRUE(Core::GetActiveTagSet(true).has_value());
  EXPECT_EQ(Core::GetActiveTagSet(true)->id, RIO_TAG_SET);
}

TEST_F(RioNetPlayTest, PlayerWithoutTheGameModeIsWarned)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  m_server->SetTagSet(Tag::TagSet(9999, "Missing Mode", {}, {}));
  EXPECT_TRUE(host_ui.WaitFor(
      "chat ERROR: You don't have the host's game mode (ID 9999). Please leave this lobby."));
  EXPECT_TRUE(host->IsGameModeActive());
  EXPECT_FALSE(Core::GetActiveTagSet(true).has_value());
}

// Fetching is off, so the client can't get the host's versions
TEST_F(RioNetPlayTest, PlayerWithOtherCodeVersionsIsWarned)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  Tag::TagSet newer = m_tag_sets.at(RIO_TAG_SET);
  newer.gecko_codes[0].version_id = 71;
  m_server->SetTagSet(newer);
  EXPECT_TRUE(host_ui.WaitFor(
      "chat ERROR: You have different versions of this game mode's codes than the host, and the "
      "host's couldn't be downloaded. Please leave this lobby and open netplay again."));
  EXPECT_FALSE(host_ui.Saw("mode Test Mode"));
  EXPECT_FALSE(Core::GetActiveTagSet(true).has_value());
}

TEST_F(RioNetPlayTest, PlayersSeeEachOthersQuickMatchRoster)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  RecordingUI guest_ui;
  const auto guest = Join("Guest", &guest_ui);
  ASSERT_TRUE(WaitUntil([&] { return guest->PortHasPlayerAssigned(1); }));

  m_server->SetQuickMatchEnabled(true);
  ASSERT_TRUE(host_ui.WaitFor("quick match 1: -, -"));
  ASSERT_TRUE(guest_ui.WaitFor("quick match 1: -, -"));

  host->SendQuickMatchRoster(0, MakeRosterJson("Away"));
  ASSERT_TRUE(guest_ui.WaitFor("quick match 1: Away, -"));
  // Players can't choose for each other
  guest->SendQuickMatchRoster(0, MakeRosterJson("Cheat"));
  guest->SendQuickMatchRoster(1, MakeRosterJson("Home"));
  ASSERT_TRUE(host_ui.WaitFor("quick match 1: Away, Home"));
  ASSERT_TRUE(guest_ui.WaitFor("quick match 1: Away, Home"));
  EXPECT_FALSE(host_ui.Saw("quick match 1: Cheat, -"));

  guest->SendQuickMatchReady(1, guest_ui.GetQuickMatchRevision(), true);
  EXPECT_TRUE(host_ui.WaitFor("quick match 1: Away, Home ready"));
}

TEST_F(RioNetPlayTest, BufferIsNeverSmallerThanEight)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  EXPECT_TRUE(host_ui.WaitFor("buffer 8"));

  host_ui.Clear();
  m_server->AdjustPadBufferSize(12);
  EXPECT_TRUE(host_ui.WaitFor("buffer 12"));
  m_server->AdjustPadBufferSize(3);
  EXPECT_TRUE(host_ui.WaitFor("buffer 8"));
  EXPECT_FALSE(host_ui.Saw("buffer 3"));
}

TEST_F(RioNetPlayTest, SpectatorGivesUpThePort)
{
  RecordingUI host_ui;
  RecordingUI guest_ui;
  const auto host = Join("Host", &host_ui);
  const auto guest = Join("Guest", &guest_ui);
  ASSERT_TRUE(WaitUntil([&] { return m_server->GetPadMapping()[1] == 2; }));
  ASSERT_TRUE(guest_ui.WaitFor("spectating 0"));

  guest_ui.Clear();
  guest->SendSpectatorSetting(true);
  EXPECT_TRUE(guest_ui.WaitFor("spectating 1"));
  EXPECT_EQ(m_server->GetPadMapping(), (NetPlay::PadMappingArray{1, 0, 0, 0}));

  guest_ui.Clear();
  guest->SendSpectatorSetting(false);
  EXPECT_TRUE(guest_ui.WaitFor("spectating 0"));
  EXPECT_EQ(m_server->GetPadMapping(), (NetPlay::PadMappingArray{1, 2, 0, 0}));

  // A spectator with a Wii Remote would stop the game when leaving
  EXPECT_EQ(m_server->GetWiimoteMapping(), (NetPlay::PadMappingArray{0, 0, 0, 0}));
}

TEST_F(RioNetPlayTest, RandomPicksReachEveryone)
{
  RecordingUI host_ui;
  RecordingUI guest_ui;
  const auto host = Join("Host", &host_ui);
  const auto guest = Join("Guest", &guest_ui);
  guest->SendCoinFlip(1);
  guest->SendStadium(4);
  guest->SendCourse("Blooper Bay - Back Tees");

  for (const RecordingUI* ui : {&host_ui, &guest_ui})
  {
    EXPECT_TRUE(ui->WaitFor("coin 1"));
    EXPECT_TRUE(ui->WaitFor("stadium 4"));
    EXPECT_TRUE(ui->WaitFor("course Blooper Bay - Back Tees"));
  }
}

TEST_F(RioNetPlayTest, OnlyTheHostSetsOptions)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  RawClient guest(m_server->GetPort(), "Guest");
  ASSERT_EQ(guest.pid, 2);
  ASSERT_TRUE(host_ui.WaitFor("joined Guest"));
  guest.WaitForServer();
  host_ui.Clear();

  NetPacket night;
  night << MessageID::NightStadium << true;
  guest.Send(night);
  NetPacket replays;
  replays << MessageID::DisableReplays << true;
  guest.Send(replays);
  NetPacket codes;
  codes << MessageID::SendCodes << std::string("Fake Code");
  guest.Send(codes);
  NetPacket reset;
  reset << MessageID::FastResetFromHUD << true;
  guest.Send(reset);
  NetPacket game_id;
  game_id << MessageID::GameID << u64{0x1234};
  guest.Send(game_id);
  EXPECT_FALSE(guest.GotBeforeServerAnswered(MessageID::GameID));

  ASSERT_TRUE(host_ui.WaitFor("coin 78"));
  EXPECT_FALSE(host_ui.Saw("night 1"));
  EXPECT_FALSE(host_ui.Saw("replays 1"));
  EXPECT_FALSE(host_ui.Saw("code Fake Code"));
  EXPECT_FALSE(host_ui.Saw("reset 2"));
}

TEST_F(RioNetPlayTest, CutOffMessagesAreIgnored)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  RawClient guest(m_server->GetPort(), "Guest");
  guest.WaitForServer();
  const auto pads = m_server->GetPadMapping();
  host_ui.Clear();

  for (const MessageID id : {MessageID::PadSpectator, MessageID::SendCodes, MessageID::CoinFlip,
                             MessageID::NightStadium, MessageID::GameID, MessageID::Stadium,
                             MessageID::DisableReplays, MessageID::FastResetFromHUD,
                             MessageID::FastResetHUDReport, MessageID::Course, MessageID::Checksum})
  {
    NetPacket packet;
    packet << id;
    guest.Send(packet);
  }

  EXPECT_FALSE(guest.GotBeforeServerAnswered(MessageID::Stadium));
  EXPECT_EQ(m_server->GetPadMapping(), pads);
  ASSERT_TRUE(host_ui.WaitFor("coin 78"));
  EXPECT_FALSE(host_ui.Saw("coin 0"));
  EXPECT_FALSE(host_ui.Saw("desync"));
}

TEST_F(RioNetPlayTest, DifferentChecksumsAreADesync)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  RawClient guest(m_server->GetPort(), "Guest");
  NetPlay::NetPlay_Enable(host.get());

  // the checksum sent is the one from five seconds ago
  NetPlay::NetPlayClient::SendChecksum(4, 240, 0xAAAA);
  NetPlay::NetPlayClient::SendChecksum(9, 1500, 0xBBBB);
  auto packet = guest.WaitFor(MessageID::Checksum);
  ASSERT_TRUE(packet.has_value());
  u32 checksum = 0;
  u8 id = 0;
  *packet >> checksum >> id;
  EXPECT_EQ(checksum, 0xAAAAu);
  EXPECT_EQ(id, 4);

  const auto send = [&guest](u32 value, u8 slot) {
    NetPacket report;
    report << MessageID::Checksum << value << slot;
    guest.Send(report);
    guest.WaitForServer();
  };

  send(0xAAAA, 4);
  send(0xAAAA, 200);
  host_ui.WaitFor("coin 77");
  EXPECT_FALSE(host_ui.Saw("desync"));
  EXPECT_FALSE(NetPlay::NetPlay_IsDesyncDetected());

  send(0xCCCC, 4);
  EXPECT_TRUE(host_ui.WaitFor("desync"));
  EXPECT_TRUE(NetPlay::NetPlay_IsDesyncDetected());
  NetPlay::NetPlay_Disable();
}

TEST_F(RioNetPlayTest, HostSharesTheGameID)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  RawClient guest(m_server->GetPort(), "Guest");
  constexpr u64 GAME_ID = 0xF123456789ABC;

  NetPlay::NetPlay_Enable(host.get());
  EXPECT_TRUE(NetPlay::NetPlayClient::sIsHost());
  NetPlay::NetPlayClient::SendGameID(GAME_ID);
  NetPlay::NetPlay_Disable();

  auto packet = guest.WaitFor(MessageID::GameID);
  ASSERT_TRUE(packet.has_value());
  u64 game_id = 0;
  *packet >> game_id;
  EXPECT_EQ(game_id, GAME_ID);
}

TEST_F(RioNetPlayTest, FastResetUsesTheEarliestHUD)
{
  RawClient host(m_server->GetPort(), "Host");
  RawClient guest(m_server->GetPort(), "Guest");
  m_server->AdjustFastResetFromHUD(true);
  ASSERT_TRUE(host.WaitFor(MessageID::FastResetFromHUD).has_value());

  host.Send(HUDReport(true, "abc", 25, "12b", "host hud"));
  host.WaitForServer();
  // one player hasn't answered yet, so starting now would leave them behind
  EXPECT_FALSE(m_server->RequestStartGame());
  EXPECT_TRUE(m_server_ui.Saw("chat Fast Reset is still syncing the game state between players. "
                              "Try again in a moment."));

  guest.Send(HUDReport(true, "abc", 24, "12a", "guest hud"));
  for (RawClient* client : {&host, &guest})
  {
    const auto hud = WaitForSelectedHUD(*client);
    ASSERT_TRUE(hud.has_value());
    EXPECT_TRUE(hud->found);
    EXPECT_EQ(hud->player, "Guest");
    EXPECT_EQ(hud->event_num, "12a");
    EXPECT_EQ(hud->json, "guest hud");
  }
}

TEST_F(RioNetPlayTest, FastResetIgnoresAnotherGamesHUD)
{
  RawClient host(m_server->GetPort(), "Host");
  RawClient guest(m_server->GetPort(), "Guest");
  m_server->AdjustFastResetFromHUD(true);

  // earlier, but from another game than the host's
  guest.Send(HUDReport(true, "def", 2, "1a", "guest hud"));
  host.Send(HUDReport(true, "abc", 25, "12b", "host hud"));
  const auto hud = WaitForSelectedHUD(guest);
  ASSERT_TRUE(hud.has_value());
  EXPECT_EQ(hud->player, "Host");
  EXPECT_EQ(hud->json, "host hud");
}

TEST_F(RioNetPlayTest, FastResetWithoutTheHostsHUD)
{
  RawClient host(m_server->GetPort(), "Host");
  RawClient guest(m_server->GetPort(), "Guest");
  m_server->AdjustFastResetFromHUD(true);
  host.Send(HUDReport(false, "", 0, "", ""));
  guest.Send(HUDReport(true, "abc", 25, "12b", "guest hud"));
  auto hud = WaitForSelectedHUD(host);
  ASSERT_TRUE(hud.has_value());
  EXPECT_EQ(hud->player, "Guest");

  m_server->AdjustFastResetFromHUD(true);
  host.Send(HUDReport(false, "", 0, "", ""));
  guest.Send(HUDReport(false, "", 0, "", ""));
  hud = WaitForSelectedHUD(host);
  ASSERT_TRUE(hud.has_value());
  EXPECT_FALSE(hud->found);
}

TEST_F(RioNetPlayTest, FastResetDoesNotWaitForSpectatorsOrPlayersWhoLeft)
{
  RawClient host(m_server->GetPort(), "Host");
  auto guest = std::make_unique<RawClient>(m_server->GetPort(), "Guest");
  RawClient spectator(m_server->GetPort(), "Spectator");
  NetPacket spectate;
  spectate << MessageID::PadSpectator << true;
  spectator.Send(spectate);
  spectator.WaitForServer();

  m_server->AdjustFastResetFromHUD(true);
  // a spectator's HUD can't be picked
  spectator.Send(HUDReport(true, "abc", 1, "0b", "spectator hud"));
  spectator.WaitForServer();
  host.Send(HUDReport(true, "abc", 25, "12b", "host hud"));
  guest.reset();

  const auto hud = WaitForSelectedHUD(spectator);
  ASSERT_TRUE(hud.has_value());
  EXPECT_EQ(hud->player, "Host");
}

TEST_F(RioNetPlayTest, FastResetWithoutAnyHUDFile)
{
  RecordingUI host_ui;
  const auto host = Join("Host", &host_ui);
  ASSERT_TRUE(host_ui.WaitFor("reset 1"));
  m_server->AdjustFastResetFromHUD(true);
  EXPECT_TRUE(host_ui.WaitFor("reset 2"));
  EXPECT_FALSE(Gecko::isLoadingFromHUD);
}
