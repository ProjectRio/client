#pragma once

#include <iostream>
#include <picojson.h>
#include <sstream>
#include <map>
#include <string>
#include <vector>
#include <optional>
#include <utility>

#include <picojson.h>
#include "sstream"

#include "Common/HttpRequest.h"
#include "Common/RioWeb.h"

enum ClientCode {
    DisableManualFielderSelect,
    DisableAntiQuickPitch,
    DisableSuperstars,
    DisableStarSkills,
    DisableAntiDingusBunt,
    EnableHazardless,
    EnableGameModeration,
    DefaultNineInnings,
    DefaultDropSpotsOff,
    DuplicateCharacters,
    DuplicateChem
};

namespace Tag
{
    // The "Quick Match Allowed" tag on Rio Web. A Game Mode needs it before its games can start from
    // saved rosters, because many modes draft or randomize teams. Matched by ID so that renaming the
    // tag doesn't break this.
    constexpr int QUICK_MATCH_ALLOWED_TAG_ID = 428;

    // The "Disable Unlimited Extra Innings" tag on Rio Web. Games in a Game Mode with it can end tied,
    // as in the original game. Matched by ID for the same reason.
    constexpr int DISABLE_UNLIMITED_EXTRA_INNINGS_TAG_ID = 565;

    // The "No Captain Required" Gecko code on Rio Web, whatever its version or name. Game Modes with
    // it let players draft a team without a captain.
    constexpr int NO_CAPTAIN_GECKO_CODE_ID = 48;

    class Tag
    {
    public:
        Tag() {}
        Tag(int in_id, std::string in_name, bool in_active, int in_date_created, std::string in_desc, int in_community_id, std::string in_type, std::optional<ClientCode> in_client_code):
            id(in_id), 
            name(in_name),
            active(in_active),
            date_created(in_date_created),
            desc(in_desc),
            community_id(in_community_id),
            type(in_type),
            client_code(in_client_code)
            {}
        int id;
        std::string name;
        bool active;
        int date_created;
        std::string desc;
        int community_id;
        std::string type;
        std::optional<ClientCode> client_code;
    };

    // The version of a Gecko code that a game mode uses
    struct GeckoCode
    {
        int code_id;  // The same for every version of the code
        int version_id;
        std::string name;
        std::string version;
        std::string code;
    };


    class TagSet
    {
    public:
        TagSet() {}
        TagSet(int in_id, std::string in_name, std::vector<Tag> in_tags, std::vector<GeckoCode> in_gecko_codes):
            id(in_id),
            name(in_name),
            tags(in_tags),
            gecko_codes(in_gecko_codes)
            {}

        int id;
        std::string name;
        std::vector<Tag> tags;
        std::vector<GeckoCode> gecko_codes;

        // What the game mode is made of, for showing to players: its tags, then its Gecko codes
        std::vector<std::string> rule_names_vector()
        {
            std::vector<std::string> names;
            for (const Tag& tag : tags) {
                names.push_back(tag.name);
            }
            for (const GeckoCode& gecko_code : gecko_codes) {
                names.push_back(gecko_code.name + " " + gecko_code.version);
            }
            return names;
        }

        std::vector<int> gecko_code_version_ids() const
        {
            std::vector<int> ids;
            for (const GeckoCode& gecko_code : gecko_codes) {
                ids.push_back(gecko_code.version_id);
            }
            return ids;
        }

        std::vector<int> tag_ids_vector()
        {
            std::vector<int> ids;
            for (Tag tag : tags) {
                ids.push_back(tag.id);
            }
            return ids;
        }

        bool has_tag(int tag_id) const
        {
            for (const Tag& tag : tags) {
                if (tag.id == tag_id) { return true; }
            }
            return false;
        }

        // Any version of the code counts
        bool has_gecko_code(int code_id) const
        {
            for (const GeckoCode& gecko_code : gecko_codes) {
                if (gecko_code.code_id == code_id) { return true; }
            }
            return false;
        }

        std::string tag_names_string()
        {
            std::stringstream sstm;
            sstm << "[";
            for (Tag tag: tags) {
                sstm << "\"" << tag.name << "\", ";
            }
            std::string names = sstm.str();
            // Remove trailing characters ", " and add closing brace
            names.pop_back();
            names.pop_back();
            names += "]";
            return names;
        }

        std::string tag_ids_string()
        {
            std::stringstream sstm;
            sstm << "[";
            for (Tag tag: tags) {
                sstm << tag.id << ", ";
            }
            std::string ids = sstm.str();
            // Remove trailing characters ", " and add closing brace
            ids.pop_back();
            ids.pop_back();
            ids += "]";
            return ids;
        }

        std::string description()
        {
            std::stringstream sstm;
            for (Tag tag: tags) {
                if (tag.type == "Competition") { sstm << tag.desc; }
            }
            return sstm.str();
        }

        // Create vector of client code enums
        std::optional<std::vector<ClientCode>> client_codes_vector() 
        {
            std::vector<ClientCode> client_codes = {};
            for (Tag tag : tags) {
                if (tag.client_code.has_value()) {
                    client_codes.push_back(tag.client_code.value());
                }
            }

            if (client_codes.size() != 0) {
                return client_codes;
            } else {
                return std::nullopt;
            }
            
        }

        // Create monster code string
        std::optional<std::vector<std::string>> gecko_codes_string() 
        {
            std::vector<std::string> code_segments;

            // The lines of every code, one after another
            for (const GeckoCode& gecko_code : gecko_codes) {
                std::istringstream code_lines(gecko_code.code);
                std::string code_line;
                while (std::getline(code_lines, code_line)) {
                    std::cout << code_line << std::endl;
                    code_segments.push_back(code_line);
                }
            }

            // if the vector is not empty return string of gecko codes
            if (code_segments.size() > 0) {
                return code_segments;
            // if vector is empty, return nullopt
            } else {
                return std::nullopt;
            }
        }
    };


    // Without a Game Mode, it's always allowed.
    static inline bool AllowsQuickMatch(const std::optional<TagSet>& tag_set)
    {
        return !tag_set || tag_set->has_tag(QUICK_MATCH_ALLOWED_TAG_ID);
    }

    // Whether games go on until someone wins. Without a Game Mode, they always do.
    static inline bool AllowsUnlimitedExtraInnings(const std::optional<TagSet>& tag_set)
    {
        return !tag_set || !tag_set->has_tag(DISABLE_UNLIMITED_EXTRA_INNINGS_TAG_ID);
    }

    // Whether a Quick Match can have a team with no captain. Without a Game Mode, it always can.
    static inline bool AllowsNoCaptain(const std::optional<TagSet>& tag_set)
    {
        return !tag_set || tag_set->has_gecko_code(NO_CAPTAIN_GECKO_CODE_ID);
    }

    static std::optional<picojson::value> ParseResponse(const std::vector<u8>& response)
    {
       const std::string response_string(reinterpret_cast<const char*>(response.data()),response.size());
       picojson::value json;
       const auto error = picojson::parse(json, response_string);
       if (!error.empty())
           return {};
       return json;
    }

    static std::optional<ClientCode> getTagClientCode(std::string tag_name, bool is_client_code) {
        if (!is_client_code){
            return std::nullopt;
        }
        
        if (tag_name == "Disable Anti Dingus Bunt") {
            return ClientCode::DisableAntiDingusBunt;
        } else if (tag_name == "Disable Manual Fielder Select") {
            return ClientCode::DisableManualFielderSelect;
        } else if (tag_name == "Disable Anti Quick Pitch") {
            return ClientCode::DisableAntiQuickPitch;
        } else if (tag_name == "Enable Hazardless") {
            return ClientCode::EnableHazardless;
        } else if (tag_name == "Enable Game Moderation") {
            return ClientCode::EnableGameModeration;
        } else if (tag_name == "Disable Superstars") {
            return ClientCode::DisableSuperstars;
        } else if (tag_name == "Disable Star Skills") {
            return ClientCode::DisableStarSkills;
        } else if (tag_name == "Default Nine Innings") {
            return ClientCode::DefaultNineInnings;
        } else if (tag_name == "Default Drop Spots Off") {
            return ClientCode::DefaultDropSpotsOff;
        } else if (tag_name == "Duplicate Characters") {
            return ClientCode::DuplicateCharacters;
        } else if (tag_name == "Duplicates and Variants Have Chem") {
            return ClientCode::DuplicateChem;
        } else {                                
            return std::nullopt;
        }
    }


    static std::optional<TagSet> convertPicoJsonTagSet(picojson::value tag_set_pico_json) {
        // Initializing variables needed for constructing TagSet
        int id;
        std::string name;
        std::vector<Tag> tags_vector;
        
        if (tag_set_pico_json.get("id").is<double>()){
            // picojson does not support the .get method for ints, so we are retrieving a double and converting to int.
            id = int(tag_set_pico_json.get("id").get<double>());
        }
        else{
            // If ID is not a double, return an empty TagSet because that is a breaking error
            return std::nullopt;
        };

        if (tag_set_pico_json.get("name").is<std::string>()){
            name = tag_set_pico_json.get("name").get<std::string>();
        }
        else{
            // If Name is not a double, return an empty TagSet because that is a breaking error
            return std::nullopt;
        };

        std::cout << "So far so good" << "\n";

        // Get a vector of picojson::values for creating Tags 
        const std::vector<picojson::value> tags = tag_set_pico_json.get("tags").get<picojson::array>();
        // Loop through the vector of picojson::values, 
        // validate that the json data meets specifications, 
        // and populate the empty tags_vector with Tags
        for (picojson::value tag : tags){
            // Initialize variables needed for Tag creation with default values
            // to use in case provided JSON data does not meet validation requirements
            int tag_id;
            std::string tag_name;
            bool active = false;
            int date_created = -1;
            std::string desc = "";
            int community_id = -1;
            std::string type = "";
            std::optional<ClientCode> client_code = std::nullopt;

            if (tag.get("id").is<double>()){
                // picojson does not support the .get method for ints, so we are retrieving a double and converting to int.
                tag_id = int(tag.get("id").get<double>());
            }
            else{
                // If ID is not a double, return an empty TagSet because that is a breaking error
                std::cout << "Invalid Tag ID" << "\n";
                return std::nullopt;
            }

            if (tag.get("name").is<std::string>()){
                tag_name = tag.get("name").get<std::string>();
            }
            else{
                // If Name is not a string, return an empty TagSet because that is a breaking error
                std::cout << "Invalid Name" << "\n";
                return std::nullopt;
            }

            if (tag.get("active").is<bool>()){ active = tag.get("active").get<bool>(); }

            // picojson does not support the .get method for ints, so we are retrieving a double and converting to int.
            if (tag.get("date_created").is<double>()){ date_created = int(tag.get("date_created").get<double>()); }
            
            if (tag.get("desc").is<std::string>()){ desc = tag.get("desc").get<std::string>(); }
            
            // picojson does not support the .get method for ints, so we are retrieving a double and converting to int.
            if (tag.get("comm_id").is<double>()){ community_id = int(tag.get("comm_id").get<double>()); }
            
            if (tag.get("type").is<std::string>()){ type = tag.get("type").get<std::string>(); }

            // Rio Web also lists the Gecko codes as tags for older clients. This one reads gecko_codes
            if (type == "Gecko Code"){ continue; }

            // Check if the tag's name is one of the Client Codes
            client_code = getTagClientCode(tag_name, (type == "Client Code"));

            Tag tag_class = Tag{
                tag_id,
                tag_name,
                active,
                date_created,
                desc,
                community_id,
                type,
                client_code
            };
            tags_vector.push_back(tag_class);    
        };

        // Playing without one of the codes would be a different game, so like a missing ID, anything
        // wrong with them is a breaking error
        if (!tag_set_pico_json.get("gecko_codes").is<picojson::array>()){
            std::cout << "No Gecko Codes list" << "\n";
            return std::nullopt;
        }
        std::vector<GeckoCode> gecko_codes;
        for (const picojson::value& code : tag_set_pico_json.get("gecko_codes").get<picojson::array>()){
            if (!code.get("gecko_code_id").is<double>() ||
                !code.get("gecko_code_version_id").is<double>() || !code.get("name").is<std::string>() ||
                !code.get("version").is<std::string>() || !code.get("code").is<std::string>()){
                std::cout << "Invalid Gecko Code" << "\n";
                return std::nullopt;
            }
            gecko_codes.push_back(GeckoCode{
                int(code.get("gecko_code_id").get<double>()),
                int(code.get("gecko_code_version_id").get<double>()),
                code.get("name").get<std::string>(),
                code.get("version").get<std::string>(),
                code.get("code").get<std::string>()
            });
        }

        TagSet tag_set = TagSet{
            id,
            name,
            tags_vector,
            gecko_codes
        };

        return tag_set;
    }

    static inline std::optional<TagSet> getTagSet(Common::HttpRequest &http, int tag_set_id){
       const Common::HttpRequest::Response response = http.Get(Common::RioWeb::URL("/tag_set/") + std::to_string(tag_set_id));

       if (!response){
           std::cout << "No Response" << "\n";
           return std::nullopt;
       }

       auto json = ParseResponse(response.value());
       if (!json){
           std::cout << "No JSON" << "\n"; 
           return std::nullopt;
       }
       
       picojson::value tag_set_pico_json = json->get("Tag Set").get<picojson::array>()[0];

       std::optional<TagSet> tag_set = convertPicoJsonTagSet(tag_set_pico_json);
       
       return tag_set;
    }

    static inline std::map<int, TagSet> getAvailableTagSets(Common::HttpRequest &http, std::string rio_key){
       std::stringstream sstm;
       sstm << "{\"Active\":\"true\", \"Rio Key\":\"" << rio_key << "\"}";
       std::string payload = sstm.str(); 
       const Common::HttpRequest::Response response = http.Post(
           Common::RioWeb::URL("/tag_set/list"),
           payload,
           {{"Content-Type", "application/json"},}
       );

       if (!response){
           std::cout << "No Response" << "\n";
           std::map<int, TagSet> empty_map;
           return empty_map;
       }

       auto json = ParseResponse(response.value());
       if (!json){
           std::cout << "No JSON" << "\n"; 
           std::map<int, TagSet> empty_map;
           return empty_map;
       }

       // Initalize vector that will be populated with TagSets and returned at end of function
       std::map<int, TagSet> tag_sets;

       // Create a vector of tag_sets as picojson objects
       std::vector<picojson::value> tag_sets_pico_json = json->get("Tag Sets").get<picojson::array>();

       // Loop through each pico json tag set object
       for (picojson::value tag_set_pico_json : tag_sets_pico_json){
           std::optional<TagSet> tag_set = convertPicoJsonTagSet(tag_set_pico_json);     

           // If tag_set is valid, add to tag_sets vector
           if (tag_set) {                
               tag_sets.insert(std::make_pair(tag_set.value().id, tag_set.value()));
           }
       }
       
       return tag_sets;
    }
}
