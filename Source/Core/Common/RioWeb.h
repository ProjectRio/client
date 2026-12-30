// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <string>
#include <string_view>

// Where Rio Web's API is. Always the live site, except in an emulator started by Bullpen, which is
// offline unless it's given a server on this machine: a test game must never reach the live site.
namespace Common::RioWeb
{
// The full address of an API path, e.g. "/populate_db/". Empty when offline
std::string URL(std::string_view path);
bool IsOnline();

// For Bullpen, before anything else runs. SetLocal takes http://127.0.0.1:<port> or
// http://localhost:<port> and returns false for anything else
void SetOffline();
bool SetLocal(std::string address);
}  // namespace Common::RioWeb
