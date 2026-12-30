// Copyright 2008 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "DolphinNoGUI/BullpenNetPlay.h"
#include "DolphinNoGUI/Platform.h"

#include <OptionParser.h>
#include <cstddef>
#include <cstdio>
#include <cstring>
#include <signal.h>
#include <string>
#include <vector>

#ifndef _WIN32
#include <unistd.h>
#else
#include <Windows.h>
#endif

#include "Common/ScopeGuard.h"
#include "Common/StringUtil.h"
#include "Core/Boot/Boot.h"
#include "Core/BootManager.h"
#include "Core/Core.h"
#include "Core/DolphinAnalytics.h"
#include "Core/Host.h"
#include "Core/Bullpen.h"
#include "Core/BullpenRecording.h"

#include "UICommon/CommandLineParse.h"
#ifdef USE_DISCORD_PRESENCE
#include "UICommon/DiscordPresence.h"
#endif
#include "UICommon/UICommon.h"

#include "InputCommon/GCAdapter.h"

#include "VideoCommon/VideoBackendBase.h"

static std::unique_ptr<Platform> s_platform;

static void signal_handler(int)
{
  const char message[] = "A signal was received. A second signal will force Dolphin to stop.\n";
#ifdef _WIN32
  puts(message);
#else
  if (write(STDERR_FILENO, message, sizeof(message)) < 0)
  {
  }
#endif

  s_platform->RequestShutdown();
}

std::vector<std::string> Host_GetPreferredLocales()
{
  return {};
}

void Host_NotifyMapLoaded()
{
}

void Host_RefreshDSPDebuggerWindow()
{
}

bool Host_UIBlocksControllerState()
{
  return false;
}

static Common::Event s_update_main_frame_event;
void Host_Message(HostMessageID id)
{
  if (id == HostMessageID::WMUserStop)
    s_platform->Stop();
}

void Host_UpdateTitle(const std::string& title)
{
  s_platform->SetTitle(title);
}

void Host_UpdateDisasmDialog()
{
}

void Host_UpdateMainFrame()
{
  s_update_main_frame_event.Set();
}

void Host_RequestRenderWindowSize(int width, int height)
{
}

bool Host_RendererHasFocus()
{
  return s_platform->IsWindowFocused();
}

bool Host_RendererHasFullFocus()
{
  // Mouse capturing isn't implemented
  return Host_RendererHasFocus();
}

bool Host_RendererIsFullscreen()
{
  return s_platform->IsWindowFullscreen();
}

void Host_YieldToUI()
{
}

void Host_TitleChanged()
{
#ifdef USE_DISCORD_PRESENCE
  Discord::UpdateDiscordPresence();
#endif
}

void Host_UpdateDiscordClientID(const std::string& client_id)
{
#ifdef USE_DISCORD_PRESENCE
  Discord::UpdateClientID(client_id);
#endif
}

bool Host_UpdateDiscordPresenceRaw(const std::string& details, const std::string& state,
                                   const std::string& large_image_key,
                                   const std::string& large_image_text,
                                   const std::string& small_image_key,
                                   const std::string& small_image_text,
                                   const int64_t start_timestamp, const int64_t end_timestamp,
                                   const int party_size, const int party_max)
{
#ifdef USE_DISCORD_PRESENCE
  return Discord::UpdateDiscordPresenceRaw(details, state, large_image_key, large_image_text,
                                           small_image_key, small_image_text, start_timestamp,
                                           end_timestamp, party_size, party_max);
#else
  return false;
#endif
}

std::unique_ptr<GBAHostInterface> Host_CreateGBAHost(std::weak_ptr<HW::GBA::Core> core)
{
  return nullptr;
}

static std::unique_ptr<Platform> GetPlatform(const optparse::Values& options)
{
  std::string platform_name = static_cast<const char*>(options.get("platform"));

#if HAVE_X11
  if (platform_name == "x11" || platform_name.empty())
    return Platform::CreateX11Platform();
#endif

#ifdef __linux__
  if (platform_name == "fbdev" || platform_name.empty())
    return Platform::CreateFBDevPlatform();
#endif

#ifdef _WIN32
  if (platform_name == "win32" || platform_name.empty())
    return Platform::CreateWin32Platform();
#endif
#ifdef __APPLE__
  if (platform_name == "macos" || platform_name.empty())
    return Platform::CreateMacOSPlatform();
#endif

  if (platform_name == "headless" || platform_name.empty())
    return Platform::CreateHeadlessPlatform();

  return nullptr;
}

#ifdef _WIN32
#define main app_main
#endif

int main(int argc, char* argv[])
{
  Core::DeclareAsHostThread();

  auto parser = CommandLineParse::CreateParser(CommandLineParse::ParserOptions::OmitGUIOptions);
  parser->add_option("-p", "--platform")
      .action("store")
      .help("Window platform to use [%choices]")
      .choices({
        "headless"
#ifdef __linux__
            ,
            "fbdev"
#endif
#if HAVE_X11
            ,
            "x11"
#endif
#ifdef _WIN32
            ,
            "win32"
#endif
#ifdef __APPLE__
            ,
            "macos"
#endif
      });

  parser->add_option("--bullpen-port")
      .action("store")
      .help("Bullpen: listen for control requests on 127.0.0.1 at this port");
  parser->add_option("--bullpen-hud")
      .action("store")
      .help("Bullpen: boot straight into the game state in this HUD file");
  parser->add_option("--bullpen-quick-match")
      .action("store")
      .help("Bullpen: start the Quick Match in this file: two rosters and the match's settings");
  parser->add_option("--bullpen-paused")
      .action("store_true")
      .help("Bullpen: pause before the first frame, until a client runs the game");
  parser->add_option("--bullpen-no-replays")
      .action("store_true")
      .help("Bullpen: turn on Disable Replays, so plays aren't replayed");
  parser->add_option("--bullpen-draw")
      .action("store_true")
      .help("Bullpen: don't skip the work of drawing the game when nothing shows it (slower)");
  parser->add_option("--bullpen-capture")
      .action("store")
      .help("Bullpen: keep a copy of every stat file, HUD and Rio Web payload in this folder");
  parser->add_option("--bullpen-rio-web")
      .action("store")
      .help("Bullpen: send games to this Rio Web server on this machine, e.g. http://127.0.0.1:5000");
  parser->add_option("--bullpen-rio-keys")
      .action("store")
      .help("Bullpen: players 1 and 2's Rio Keys on that server, with a comma between them");
  parser->add_option("--bullpen-tag-set")
      .action("store")
      .type("int")
      .help("Bullpen: play this game mode of that server's, by its id");
  parser->add_option("--bullpen-netplay-host")
      .action("store")
      .help("Bullpen: host a netplay game on this port, and start it once someone joins");
  parser->add_option("--bullpen-netplay-join")
      .action("store")
      .help("Bullpen: join the netplay game hosted on this machine at this port");
  parser->add_option("--bullpen-netplay-name")
      .action("store")
      .help("Bullpen: this player's name in netplay");
  parser->add_option("--bullpen-netplay-golf")
      .action("store_true")
      .help("Bullpen: host the netplay game in Auto Golf Mode");
  parser->add_option("--bullpen-replay")
      .action("store")
      .help("Bullpen: run the stat tracker over a recording of a game, instead of running a game");

  optparse::Values& options = CommandLineParse::ParseArguments(parser.get(), argc, argv);
  std::vector<std::string> args = parser->args();

  if (options.is_set("bullpen_replay"))
  {
    Bullpen::ReplayOptions replay;
    replay.recording = static_cast<const char*>(options.get("bullpen_replay"));
    if (options.is_set("bullpen_hud"))
      replay.hud_path = static_cast<const char*>(options.get("bullpen_hud"));
    if (options.is_set("bullpen_capture"))
      replay.capture_dir = static_cast<const char*>(options.get("bullpen_capture"));
    UICommon::SetUserDirectory(
        options.is_set("user") ? static_cast<const char*>(options.get("user")) : "");
    UICommon::Init();
    UICommon::InitControllers(WindowSystemInfo{});  // UICommon::Shutdown expects them
    const int result = Bullpen::Replay(replay);
    UICommon::ShutdownControllers();
    UICommon::Shutdown();
    return result;
  }

  std::optional<std::string> save_state_path;
  if (options.is_set("save_state"))
  {
    save_state_path = static_cast<const char*>(options.get("save_state"));
  }

  std::unique_ptr<BootParameters> boot;
  bool game_specified = false;
  if (options.is_set("exec"))
  {
    const std::list<std::string> paths_list = options.all("exec");
    const std::vector<std::string> paths{std::make_move_iterator(std::begin(paths_list)),
                                         std::make_move_iterator(std::end(paths_list))};
    boot = BootParameters::GenerateFromFile(
        paths, BootSessionData(save_state_path, DeleteSavestateAfterBoot::No));
    game_specified = true;
  }
  else if (options.is_set("nand_title"))
  {
    const std::string hex_string = static_cast<const char*>(options.get("nand_title"));
    if (hex_string.length() != 16)
    {
      fprintf(stderr, "Invalid title ID\n");
      parser->print_help();
      return 1;
    }
    const u64 title_id = std::stoull(hex_string, nullptr, 16);
    boot = std::make_unique<BootParameters>(BootParameters::NANDTitle{title_id});
  }
  else if (args.size())
  {
    boot = BootParameters::GenerateFromFile(
        args.front(), BootSessionData(save_state_path, DeleteSavestateAfterBoot::No));
    args.erase(args.begin());
    game_specified = true;
  }
  else
  {
    parser->print_help();
    return 0;
  }

  std::string user_directory;
  if (options.is_set("user"))
    user_directory = static_cast<const char*>(options.get("user"));

  s_platform = GetPlatform(options);
  if (!s_platform || !s_platform->Init())
  {
    fprintf(stderr, "No platform found, or failed to initialize.\n");
    return 1;
  }

  const WindowSystemInfo wsi = s_platform->GetWindowSystemInfo();

  UICommon::SetUserDirectory(user_directory);
  UICommon::Init();
  UICommon::InitControllers(wsi);

  Common::ScopeGuard ui_common_guard([] {
    UICommon::ShutdownControllers();
    UICommon::Shutdown();
  });

  if (save_state_path && !game_specified)
  {
    fprintf(stderr, "A save state cannot be loaded without specifying a game to launch.\n");
    return 1;
  }

  Core::AddOnStateChangedCallback([](Core::State state) {
    if (state == Core::State::Uninitialized)
      s_platform->Stop();
  });

#ifdef _WIN32
  signal(SIGINT, signal_handler);
  signal(SIGTERM, signal_handler);
#else
  // Shut down cleanly on SIGINT and SIGTERM
  struct sigaction sa;
  sa.sa_handler = signal_handler;
  sigemptyset(&sa.sa_mask);
  sa.sa_flags = SA_RESETHAND;
  sigaction(SIGINT, &sa, nullptr);
  sigaction(SIGTERM, &sa, nullptr);
#endif

  if (options.is_set("bullpen_port"))
  {
    Bullpen::Options pen;
    pen.port = static_cast<u16>(std::stoi(static_cast<const char*>(options.get("bullpen_port"))));
    if (options.is_set("bullpen_hud"))
      pen.hud_path = static_cast<const char*>(options.get("bullpen_hud"));
    // In netplay the lobby starts it
    if (options.is_set("bullpen_quick_match") && !options.is_set("bullpen_netplay_host") &&
        !options.is_set("bullpen_netplay_join"))
    {
      pen.quick_match_path = static_cast<const char*>(options.get("bullpen_quick_match"));
    }
    pen.start_paused = options.is_set("bullpen_paused");
    pen.no_replays = options.is_set("bullpen_no_replays");
    pen.draw = options.is_set("bullpen_draw");
    if (options.is_set("bullpen_capture"))
      pen.capture_dir = static_cast<const char*>(options.get("bullpen_capture"));
    if (options.is_set("bullpen_rio_web"))
      pen.rio_web = static_cast<const char*>(options.get("bullpen_rio_web"));
    if (options.is_set("bullpen_rio_keys"))
      pen.rio_keys = SplitString(static_cast<const char*>(options.get("bullpen_rio_keys")), ',');
    if (options.is_set("bullpen_tag_set"))
      pen.tag_set = static_cast<int>(options.get("bullpen_tag_set"));
    if (!Bullpen::Start(pen))
      return 1;
  }
  Common::ScopeGuard bullpen_guard([] { Bullpen::Shutdown(); });

  Common::ScopeGuard netplay_guard([] { BullpenNetPlay::Shutdown(); });
  const bool netplay_host = options.is_set("bullpen_netplay_host");
  if (netplay_host || options.is_set("bullpen_netplay_join"))
  {
    // Bullpen is what keeps a test off the live Rio Web, which netplay asks about its players
    if (!options.is_set("bullpen_port") || !options.is_set("exec"))
    {
      fprintf(stderr, "Bullpen netplay needs --bullpen-port and --exec\n");
      return 1;
    }
    BullpenNetPlay::Options net;
    net.host = netplay_host;
    net.port = static_cast<u16>(std::stoi(static_cast<const char*>(
        options.get(netplay_host ? "bullpen_netplay_host" : "bullpen_netplay_join"))));
    net.player_name = options.is_set("bullpen_netplay_name") ?
                          static_cast<const char*>(options.get("bullpen_netplay_name")) :
                          (netplay_host ? "Bullpen" : "Bullpen 2");
    net.game_path = options.all("exec").front();
    net.from_hud = options.is_set("bullpen_hud");
    if (options.is_set("bullpen_quick_match"))
      net.quick_match_path = static_cast<const char*>(options.get("bullpen_quick_match"));
    net.no_replays = options.is_set("bullpen_no_replays");
    net.golf = options.is_set("bullpen_netplay_golf");
    net.on_end = [] {
      if (s_platform)
        s_platform->Stop();
    };
    boot = BullpenNetPlay::Join(std::move(net));
    if (!boot)
      return 1;
  }

  DolphinAnalytics::Instance().ReportDolphinStart("nogui");

  if (!BootManager::BootCore(std::move(boot), wsi))
  {
    fprintf(stderr, "Could not boot the specified file\n");
    return 1;
  }

#ifdef USE_DISCORD_PRESENCE
  Discord::UpdateDiscordPresence();
#endif

  s_platform->MainLoop();
  BullpenNetPlay::Stop();
  Core::Stop();

  Core::Shutdown();
  s_platform.reset();

  return 0;
}

#ifdef _WIN32
int wmain(int, wchar_t*[], wchar_t*[])
{
  std::vector<std::string> args = Common::CommandLineToUtf8Argv(GetCommandLineW());
  const int argc = static_cast<int>(args.size());
  std::vector<char*> argv(args.size());
  for (size_t i = 0; i < args.size(); ++i)
    argv[i] = args[i].data();

  return main(argc, argv.data());
}

#undef main
#endif
