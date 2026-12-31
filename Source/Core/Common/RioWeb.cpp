// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Common/RioWeb.h"

#include <algorithm>
#include <utility>

namespace Common::RioWeb
{
static std::string s_address = "https://api.projectrio.app";

std::string URL(std::string_view path)
{
  return s_address.empty() ? std::string{} : s_address + std::string{path};
}

bool IsOnline()
{
  return !s_address.empty();
}

void SetOffline()
{
  s_address.clear();
}

bool SetLocal(std::string address)
{
  while (address.ends_with('/'))
    address.pop_back();
  for (const std::string_view host : {"http://127.0.0.1:", "http://localhost:"})
  {
    if (!address.starts_with(host))
      continue;
    // Only a port may follow: "http://localhost:x@elsewhere" is another machine
    const std::string_view port = std::string_view{address}.substr(host.size());
    if (port.empty() || !std::all_of(port.begin(), port.end(), [](char c) { return c >= '0' && c <= '9'; }))
      return false;
    s_address = std::move(address);
    return true;
  }
  return false;
}
}  // namespace Common::RioWeb
