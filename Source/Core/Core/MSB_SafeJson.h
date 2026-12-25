// Copyright 2026 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <cmath>
#include <cstddef>
#include <limits>
#include <optional>
#include <string>

#include <picojson.h>

#include "Common/Logging/Log.h"

// Reads JSON that can't be trusted: HUD files and rosters come from disk and from other players.
// picojson's get<T>() aborts on a type mismatch and at() throws on a missing key, so fields are only
// read through the TryGet helpers below: they check the key and its type, log the field's name and
// return false, and the caller returns its usual failure result.
namespace MSBSafeJson
{
// Far deeper than anything Rio writes.
constexpr int MAX_JSON_DEPTH = 100;
// picojson::parse can also take Rio down on its own: a number too big for a double ("1e999")
// reaches the abort in value(double), and it recurses once per level of nesting with no limit.
class ParseContext : public picojson::default_parse_context
{
public:
    ParseContext(picojson::value* out, int depth, bool* hasBadNumber)
        : picojson::default_parse_context(out), m_depth(depth), m_hasBadNumber(hasBadNumber)
    {
    }

    bool set_number(double f)
    {
        // picojson ignores this function's result, so a flag has to carry the failure out.
        if (!std::isfinite(f))
        {
            *m_hasBadNumber = true;
            return true;
        }
        return picojson::default_parse_context::set_number(f);
    }

    template <typename Iter>
    bool parse_array_item(picojson::input<Iter>& in, size_t)
    {
        if (m_depth >= MAX_JSON_DEPTH)
            return false;
        picojson::array& a = out_->get<picojson::array>();
        a.push_back(picojson::value());
        ParseContext ctx(&a.back(), m_depth + 1, m_hasBadNumber);
        return picojson::_parse(ctx, in);
    }

    template <typename Iter>
    bool parse_object_item(picojson::input<Iter>& in, const std::string& key)
    {
        if (m_depth >= MAX_JSON_DEPTH)
            return false;
        picojson::object& o = out_->get<picojson::object>();
        ParseContext ctx(&o[key], m_depth + 1, m_hasBadNumber);
        return picojson::_parse(ctx, in);
    }

private:
    int m_depth;
    bool* m_hasBadNumber;
};

// Returns the root object, which lives in v, or nullptr if there isn't one.
inline const picojson::object* ParseObject(const std::string& json, picojson::value& v)
{
    bool hasBadNumber = false;
    ParseContext ctx(&v, 0, &hasBadNumber);
    std::string err;
    picojson::_parse(ctx, json.begin(), json.end(), &err);

    if (!err.empty())
    {
        ERROR_LOG_FMT(COMMON, "Failed to parse JSON ({})", err);
        return nullptr;
    }

    if (hasBadNumber)
    {
        ERROR_LOG_FMT(COMMON, "JSON has a number that is out of range");
        return nullptr;
    }

    if (!v.is<picojson::object>())
    {
        ERROR_LOG_FMT(COMMON, "JSON is not an object");
        return nullptr;
    }

    return &v.get<picojson::object>();
}

inline bool TryGetString(const picojson::object& obj, const std::string& key, std::string* out)
{
    const auto it = obj.find(key);
    if (it == obj.end() || !it->second.is<std::string>())
    {
        ERROR_LOG_FMT(COMMON, "JSON field '{}' is missing or not a string.", key);
        return false;
    }
    *out = it->second.get<std::string>();
    return true;
}

inline bool TryGetNumber(const picojson::object& obj, const std::string& key, double* out)
{
    const auto it = obj.find(key);
    if (it == obj.end() || !it->second.is<double>())
    {
        ERROR_LOG_FMT(COMMON, "JSON field '{}' is missing or not a number.", key);
        return false;
    }
    *out = it->second.get<double>();
    return true;
}

inline bool TryGetObject(const picojson::object& obj, const std::string& key, const picojson::object** out)
{
    const auto it = obj.find(key);
    if (it == obj.end() || !it->second.is<picojson::object>())
    {
        ERROR_LOG_FMT(COMMON, "JSON field '{}' is missing or not an object.", key);
        return false;
    }
    *out = &it->second.get<picojson::object>();
    return true;
}

inline bool TryGetArray(const picojson::object& obj, const std::string& key, const picojson::array** out)
{
    const auto it = obj.find(key);
    if (it == obj.end() || !it->second.is<picojson::array>())
    {
        ERROR_LOG_FMT(COMMON, "JSON field '{}' is missing or not an array.", key);
        return false;
    }
    *out = &it->second.get<picojson::array>();
    return true;
}

// Casting a double that doesn't fit the target type is undefined behaviour, so check it first.
// Fractions truncate, the same as the cast.
template <typename T>
bool TryConvertToInt(double number, const std::string& name, T* out)
{
    const double truncated = std::trunc(number);
    if (truncated < static_cast<double>(std::numeric_limits<T>::lowest()) ||
        truncated > static_cast<double>(std::numeric_limits<T>::max()))
    {
        ERROR_LOG_FMT(COMMON, "JSON field '{}' is out of range ({}).", name, number);
        return false;
    }
    *out = static_cast<T>(truncated);
    return true;
}

template <typename T>
bool TryGetInt(const picojson::object& obj, const std::string& key, T* out)
{
    double number = 0;
    return TryGetNumber(obj, key, &number) && TryConvertToInt(number, key, out);
}

// For fields a file may leave out: a missing key is fine and leaves out unset, a bad value is not.
template <typename T>
bool TryGetOptionalInt(const picojson::object& obj, const std::string& key, std::optional<T>* out)
{
    if (!obj.count(key))
        return true;
    T value = 0;
    if (!TryGetInt(obj, key, &value))
        return false;
    *out = value;
    return true;
}

template <typename T>
bool TryGetArrayInt(const picojson::array& array, size_t index, const std::string& name, T* out)
{
    if (!array[index].is<double>())
    {
        ERROR_LOG_FMT(COMMON, "JSON field '{}' has an entry that is not a number.", name);
        return false;
    }
    return TryConvertToInt(array[index].get<double>(), name, out);
}
}  // namespace MSBSafeJson
