// Copyright 2010 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <array>
#include <atomic>
#include <chrono>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "Common/CommonTypes.h"
#include "Common/Event.h"
#include "Common/SPSCQueue.h"
#include "Common/TraversalClient.h"
#include "Core/LocalPlayers.h"
#include "Core/HW/WiimoteEmu/DesiredWiimoteState.h"
#include "Core/NetPlayProto.h"
#include "Core/NetPlayQuickMatch.h"
#include "Core/SyncIdentifier.h"
#include "InputCommon/GCPadStatus.h"

class BootSessionData;

namespace IOS::HLE::FS
{
class FileSystem;
}

namespace UICommon
{
class GameFile;
}

namespace Tag
{
class TagSet;
}

namespace NetPlay
{
class NetPlayUI
{
public:
  virtual ~NetPlayUI() {}
  virtual void BootGame(const std::string& filename,
                        std::unique_ptr<BootSessionData> boot_session_data) = 0;
  virtual void StopGame() = 0;
  virtual bool IsHosting() const = 0;

  virtual void Update() = 0;
  virtual void AppendChat(const std::string& msg) = 0;

  virtual void OnMsgChangeGame(const SyncIdentifier& sync_identifier,
                               const std::string& netplay_name) = 0;
  virtual void OnMsgChangeGBARom(int pad, const NetPlay::GBAConfig& config) = 0;
  virtual void OnMsgStartGame() = 0;
  virtual void OnMsgStopGame() = 0;
  virtual void OnMsgPowerButton() = 0;
  virtual void OnPlayerConnect(const std::string& player) = 0;
  virtual void OnPlayerDisconnect(const std::string& player) = 0;
  virtual void OnPadMappingChanged() = 0;  // Project Rio
  virtual void OnPadBufferChanged(u32 buffer) = 0;
  virtual void OnHostInputAuthorityChanged(bool enabled) = 0;
  virtual void OnDesync(u32 frame, const std::string& player) = 0;
  virtual void OnConnectionLost() = 0;
  virtual void OnConnectionError(const std::string& message) = 0;
  virtual void OnTraversalError(Common::TraversalClient::FailureReason error) = 0;
  virtual void OnTraversalStateChanged(Common::TraversalClient::State state) = 0;
  virtual void OnGameStartAborted() = 0;
  virtual void OnGolferChanged(bool is_golfer, const std::string& golfer_name) = 0;
  // Project Rio
  virtual void OnGameMode(std::string mode, std::string description,
                          std::vector<std::string> tags) = 0;
  virtual void StartingMsg(bool is_tagset) = 0;
  virtual void OnCoinFlipResult(int coinFlip) = 0;
  virtual void OnNightResult(bool is_night) = 0;
  virtual void OnDisableReplaysResult(bool disable) = 0;
  virtual void OnFastResetFromHUDResult(int load_from_hud_result_code) = 0;
  virtual void OnQuickMatchChanged(const QuickMatch& match) = 0;
  virtual void OnActiveGeckoCodes(std::string codeStr) = 0;
  virtual void OnRandomStadiumResult(int stadium) = 0;
  virtual void OnCourseResult(std::string message) = 0;
  virtual void SetSpectating(bool spectating) = 0;
  // End of Project Rio's messages
  virtual void OnTtlDetermined(u8 ttl) = 0;

  virtual bool IsRecording() = 0;
  virtual std::shared_ptr<const UICommon::GameFile>
  FindGameFile(const SyncIdentifier& sync_identifier,
               SyncIdentifierComparison* found = nullptr) = 0;
  virtual std::string FindGBARomPath(const std::array<u8, 20>& hash, std::string_view title,
                                     int device_number) = 0;
  virtual void ShowGameDigestDialog(const std::string& title) = 0;
  virtual void SetGameDigestProgress(int pid, int progress) = 0;
  virtual void SetGameDigestResult(int pid, const std::string& result) = 0;
  virtual void AbortGameDigest() = 0;

  virtual void OnIndexAdded(bool success, std::string error) = 0;
  virtual void OnIndexRefreshFailed(std::string error) = 0;

  virtual void ShowChunkedProgressDialog(const std::string& title, u64 data_size,
                                         std::span<const int> players) = 0;
  virtual void HideChunkedProgressDialog() = 0;
  virtual void SetChunkedProgress(int pid, u64 progress) = 0;

  virtual void SetHostWiiSyncData(std::vector<u64> titles, std::string redirect_folder) = 0;
};

class Player
{
public:
  PlayerId pid{};
  std::string name;
  std::string riokey;  // Project Rio: the player's Rio Key, sent when joining
  std::string revision;
  u32 ping = 0;
  SyncIdentifierComparison game_status = SyncIdentifierComparison::Unknown;

  bool IsHost() const { return pid == 1; }
};

class NetPlayClient : public Common::TraversalClientClient
{
public:
  void ThreadFunc();
  void SendAsync(NetPacket&& packet, u8 channel_id = DEFAULT_CHANNEL);

  NetPlayClient(const std::string& address, const u16 port, NetPlayUI* dialog,
                const NetTraversalConfig& traversal_config,
                LocalPlayers::LocalPlayers::Player* player, std::map<int, Tag::TagSet>* tagset_map);
  ~NetPlayClient() override;

  std::vector<const Player*> GetPlayers();
  const NetSettings& GetNetSettings() const;

  // Called from the GUI thread.
  bool IsConnected() const { return m_is_connected; }
  // Project Rio
  bool IsDesyncDetected() const { return m_desync_detected; }
  bool IsGameModeActive() const { return m_game_mode_active; }
  // Looks for the selected game again, for when the games list changes
  void RequestGameStatusUpdate();
  bool StartGame(const std::string& path);
  void InvokeStop();
  bool StopGame();
  void Stop();
  bool ChangeGame(const std::string& game);
  void SendChatMessage(const std::string& msg);
  // Project Rio
  void SendSpectatorSetting(bool spectator);
  void SendCoinFlip(int randNum);
  void SendNightStadium(bool is_night);
  void SendStadium(int stadium);
  void SendDisableReplays(bool disable);
  void SendFastResetFromHUD(bool load_from_hud);
  void SendQuickMatchRoster(u8 side, const std::string& roster_json);
  void SendQuickMatchReady(u8 side, u32 revision, bool ready);
  void SendCourse(std::string message);
  // End of Project Rio's messages
  void RequestStopGame();
  void SendPowerButtonEvent();
  void RequestGolfControl(PlayerId pid);
  void RequestGolfControl();
  std::string GetCurrentGolfer();

  // Send and receive pads values
  struct WiimoteDataBatchEntry
  {
    int wiimote;
    WiimoteEmu::SerializedWiimoteState* state;
  };
  bool WiimoteUpdate(const std::span<WiimoteDataBatchEntry>& entries);
  bool GetNetPads(int pad_nb, bool from_vi, GCPadStatus* pad_status);

  u64 GetInitialRTCValue() const;

  void OnTraversalStateChanged() override;
  void OnConnectReady(ENetAddress addr) override;
  void OnConnectFailed(Common::TraversalConnectFailedReason reason) override;
  void OnTtlDetermined(u8 ttl) override {}

  bool IsFirstInGamePad(int ingame_pad) const;
  int NumLocalPads() const;
  int NumLocalWiimotes() const;

  int InGamePadToLocalPad(int ingame_pad) const;
  int LocalPadToInGamePad(int local_pad) const;
  int InGameWiimoteToLocalWiimote(int ingame_wiimote) const;
  int LocalWiimoteToInGameWiimote(int local_wiimote) const;

  bool PlayerHasControllerMapped(PlayerId pid) const;
  bool LocalPlayerHasControllerMapped() const;
  bool IsLocalPlayer(PlayerId pid) const;
  const PlayerId& GetLocalPlayerId() const;
  bool PortHasPlayerAssigned(int port);  // Project Rio

  static void SendTimeBase();

  // Project Rio: what the stat tracker and the on-screen overlays need from netplay
  static void SendChecksum(u8 checksumId, u64 frame, u32 checksum);
  static void SendGameID(u64 gameId);
  static bool sIsHost();
  static bool isGolfMode();
  static std::string GetNetplayNames(u8 PortInt);
  static std::map<int, LocalPlayers::LocalPlayers::Player> getNetplayerUserInfo();
  static u32 sGetPlayersMaxPing();
  // Written by the network thread, read by the CPU thread
  std::atomic<u32> maxPing = 0;

  bool DoAllPlayersHaveGame();

  const PadMappingArray& GetPadMapping() const;
  const GBAConfigArray& GetGBAConfig() const;
  const PadMappingArray& GetWiimoteMapping() const;

  void AdjustPadBufferSize(unsigned int size);

  void SetWiiSyncData(std::unique_ptr<IOS::HLE::FS::FileSystem> fs, std::vector<u64> titles,
                      std::string redirect_folder);

  static SyncIdentifier GetSDCardIdentifier();

protected:
  // Project Rio: the public constructor validates the player's Rio account and then calls these
  // two. Tests derive from this class so that they can connect without contacting the Rio server.
  NetPlayClient(NetPlayUI* dialog, LocalPlayers::LocalPlayers::Player* player,
                std::map<int, Tag::TagSet>* tagset_map);
  void ConnectToHost(const std::string& address, u16 port,
                     const NetTraversalConfig& traversal_config);

  struct AsyncQueueEntry
  {
    NetPacket packet;
    u8 channel_id = 0;
  };

  void ClearBuffers();

  struct
  {
    std::recursive_mutex game;
    // lock order
    std::recursive_mutex players;
    std::recursive_mutex async_queue_write;
  } m_crit;

  Common::SPSCQueue<AsyncQueueEntry> m_async_queue;

  std::array<Common::SPSCQueue<GCPadStatus>, 4> m_pad_buffer;
  std::array<Common::SPSCQueue<WiimoteEmu::SerializedWiimoteState>, 4> m_wiimote_buffer;

  std::array<GCPadStatus, 4> m_last_pad_status{};
  std::array<bool, 4> m_first_pad_status_received{};

  std::chrono::time_point<std::chrono::steady_clock> m_buffer_under_target_last;

  NetPlayUI* m_dialog = nullptr;

  ENetHost* m_client = nullptr;
  ENetPeer* m_server = nullptr;
  std::thread m_thread;

  SyncIdentifier m_selected_game;
  Common::Flag m_is_running{false};
  Common::Flag m_do_loop{true};

  // In non-host input authority mode, this is how many packets each client should
  // try to keep in-flight to the other clients. In host input authority mode, this is how
  // many incoming input packets need to be queued up before the client starts
  // speeding up the game to drain the buffer.
  unsigned int m_target_buffer_size = 20;
  bool m_host_input_authority = false;
  PlayerId m_current_golfer = 1;

  // This bool will stall the client at the start of GetNetPads, used for switching input control
  // without deadlocking. Use the correspondingly named Event to wake it up.
  bool m_wait_on_input;
  bool m_wait_on_input_received;

  Player* m_local_player = nullptr;

  u32 m_current_game = 0;

  bool m_is_recording = false;

private:
  enum class ConnectionState
  {
    WaitingForTraversalClientConnection,
    WaitingForTraversalClientConnectReady,
    Connecting,
    WaitingForHelloResponse,
    Connected,
    Failure
  };

  void SendStartGamePacket();
  void SendStopGamePacket();

  void SyncSaveDataResponse(bool success);
  void SyncCodeResponse(bool success);

  bool PollLocalPad(int local_pad, NetPacket& packet);
  void SendPadHostPoll(PadIndex pad_num);

  bool AddLocalWiimoteToBuffer(int local_wiimote, const WiimoteEmu::SerializedWiimoteState& state,
                               NetPacket& packet);

  void AddPadStateToPacket(int in_game_pad, const GCPadStatus& np, NetPacket& packet);
  void AddWiimoteStateToPacket(int in_game_pad, const WiimoteEmu::SerializedWiimoteState& np,
                               NetPacket& packet);
  void Send(const NetPacket& packet, u8 channel_id = DEFAULT_CHANNEL);
  void Disconnect();
  bool Connect();
  void SendGameStatus();
  void ComputeGameDigest(const SyncIdentifier& sync_identifier);
  void DisplayPlayersPing();
  void AutoGolfMode();  // Project Rio
  u32 GetPlayersMaxPing() const;

  void OnData(NetPacket& packet);
  void OnPlayerJoin(NetPacket& packet);
  void OnPlayerLeave(NetPacket& packet);
  void OnChatMessage(NetPacket& packet);
  void OnChunkedDataStart(NetPacket& packet);
  void OnChunkedDataEnd(NetPacket& packet);
  void OnChunkedDataPayload(NetPacket& packet);
  void OnChunkedDataAbort(NetPacket& packet);
  void OnPadMapping(NetPacket& packet);
  void OnWiimoteMapping(NetPacket& packet);
  void OnGBAConfig(NetPacket& packet);
  void OnPadData(NetPacket& packet);
  void OnPadHostData(NetPacket& packet);
  void OnWiimoteData(NetPacket& packet);
  void OnPadBuffer(NetPacket& packet);
  void OnHostInputAuthority(NetPacket& packet);
  void OnGolfSwitch(NetPacket& packet);
  void OnGolfPrepare(NetPacket& packet);
  void OnChangeGame(NetPacket& packet);
  void OnGameStatus(NetPacket& packet);
  void OnStartGame(NetPacket& packet);
  void OnStopGame(NetPacket& packet);
  void OnPowerButton();
  void OnPing(NetPacket& packet);
  void OnPlayerPingData(NetPacket& packet);
  void OnDesyncDetected(NetPacket& packet);
  void OnSyncSaveData(NetPacket& packet);
  void OnSyncSaveDataNotify(NetPacket& packet);
  void OnSyncSaveDataRaw(NetPacket& packet);
  void OnSyncSaveDataGCI(NetPacket& packet);
  void OnSyncSaveDataWii(NetPacket& packet);
  void OnSyncSaveDataGBA(NetPacket& packet);
  void OnSyncCodes(NetPacket& packet);
  void OnSyncCodesNotify();
  void OnSyncCodesNotifyGecko(NetPacket& packet);
  void OnSyncCodesDataGecko(NetPacket& packet);
  void OnSyncCodesNotifyAR(NetPacket& packet);
  void OnSyncCodesDataAR(NetPacket& packet);
  void OnComputeGameDigest(NetPacket& packet);
  void OnGameDigestProgress(NetPacket& packet);
  void OnGameDigestResult(NetPacket& packet);
  void OnGameDigestError(NetPacket& packet);
  void OnGameDigestAbort();

  // Project Rio
  void OnGameModeMsg(NetPacket& packet);
  void OnCodesFetched();
  void UseGameMode(std::optional<Tag::TagSet> tagset);
  void OnSendCodesMsg(NetPacket& packet);
  void OnCoinFlipMsg(NetPacket& packet);
  void OnNightMsg(NetPacket& packet);
  void OnChecksumMsg(NetPacket& packet);
  void OnGameIDMsg(NetPacket& packet);
  void OnStadiumMsg(NetPacket& packet);
  void OnCourseMsg(NetPacket& packet);
  void OnDisableReplaysMsg(NetPacket& packet);
  void OnFastResetFromHUDMsg(NetPacket& packet);
  void OnFastResetHUDSelectedMsg(NetPacket& packet);
  void OnQuickMatchStateMsg(NetPacket& packet);
  std::optional<u8> GetFastResetPlayerNames(std::string& p1_username,
                                            std::string& p2_username) const;

  // Result of validating our own HUD file for the last fast reset request, shown if no player
  // turns out to have a usable HUD.
  int m_fast_reset_local_result = 2;
  std::string m_fast_reset_local_error;

  bool m_quick_match_locked = false;

  int framesAsGolfer = 0;

  std::atomic<bool> m_desync_detected = false;
  std::atomic<bool> m_game_mode_active = false;
  bool m_missing_game_mode = false;
  // Set while getting the host's versions of the codes. Only the netplay thread uses it.
  struct CodeFetch;
  std::unique_ptr<CodeFetch> m_code_fetch;
  bool m_received_game_mode = false;
  std::atomic<bool> m_game_status_requested = false;
  // Whether a game mode was on when this player was last told that their copy is different. Empty
  // if it isn't different.
  std::optional<bool> m_different_copy_message;
  std::map<int, Tag::TagSet>* TagSetMap = nullptr;
  std::string m_player_key;
  // Used by the CPU and network threads.
  static constexpr u8 CHECKSUM_SLOTS = 16;
  std::array<std::atomic<u32>, CHECKSUM_SLOTS> ourChecksum{};
  // End of Project Rio's members

  bool m_is_connected = false;
  ConnectionState m_connection_state = ConnectionState::Failure;

  PlayerId m_pid = 0;
  NetSettings m_net_settings{};
  std::map<PlayerId, Player> m_players;
  std::string m_host_spec;
  std::string m_player_name;
  bool m_connecting = false;
  Common::TraversalClient* m_traversal_client = nullptr;
  std::thread m_game_digest_thread;
  bool m_should_compute_game_digest = false;
  Common::Event m_gc_pad_event;
  Common::Event m_wii_pad_event;
  Common::Event m_first_pad_status_received_event;
  Common::Event m_wait_on_input_event;
  u8 m_sync_save_data_count = 0;
  u8 m_sync_save_data_success_count = 0;
  u16 m_sync_gecko_codes_count = 0;
  u16 m_sync_gecko_codes_success_count = 0;
  bool m_sync_gecko_codes_complete = false;
  u16 m_sync_ar_codes_count = 0;
  u16 m_sync_ar_codes_success_count = 0;
  bool m_sync_ar_codes_complete = false;
  std::unordered_map<u32, NetPacket> m_chunked_data_receive_queue;

  u64 m_initial_rtc = 0;
  u32 m_timebase_frame = 0;

  std::unique_ptr<IOS::HLE::FS::FileSystem> m_wii_sync_fs;
  std::vector<u64> m_wii_sync_titles;
  std::string m_wii_sync_redirect_folder;
};

void NetPlay_Enable(NetPlayClient* const np);
void NetPlay_Disable();
bool NetPlay_GetWiimoteData(const std::span<NetPlayClient::WiimoteDataBatchEntry>& entries);
unsigned int NetPlay_GetLocalWiimoteForSlot(unsigned int slot);
bool NetPlay_IsClientDesyncDetected();  // Project Rio
}  // namespace NetPlay
