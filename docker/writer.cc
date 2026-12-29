// Write the files Valhalla's parseways/parserelations/parsenodes stages would have produced, so
// that `valhalla_build_tiles -s constructedges` can build tiles with no OSM input.
//
// Reads typed way nodes and text tables from build_manifest.py. Uses Valhalla's own structs, which are
// internal and change between versions, so it has to be compiled against the release that will build
// the tiles, and refuses any release it has not been tested with.

#include <valhalla/baldr/conditional_speed_limit.h>
#include <valhalla/baldr/graphconstants.h>
#include <valhalla/config.h>
#include <valhalla/midgard/sequence.h>
#include <valhalla/mjolnir/osmaccess.h>
#include <valhalla/mjolnir/osmdata.h>
#include <valhalla/mjolnir/osmlinguistic.h>
#include <valhalla/mjolnir/osmnodelinguistic.h>
#include <valhalla/mjolnir/osmway.h>
#include <valhalla/mjolnir/timeparsing.h>

#include <algorithm>
#include <bit>
#include <charconv>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <vector>

using namespace valhalla::baldr;
using namespace valhalla::mjolnir;
using valhalla::midgard::sequence;

static_assert(std::string_view(VALHALLA_VERSION) == OV_EXPECTED_VERSION,
              "Valhalla headers do not match the selected release");

// These values cross the Python / Rust / native boundary as integers in Parquet.
// Fail the version matrix before a changed Valhalla enum can reinterpret them.
static_assert(kAutoAccess == 1 && kPedestrianAccess == 2 && kBicycleAccess == 4 &&
              kTruckAccess == 8 && kEmergencyAccess == 16 && kTaxiAccess == 32 &&
              kBusAccess == 64 && kHOVAccess == 128 && kWheelchairAccess == 256 &&
              kMopedAccess == 512 && kMotorcycleAccess == 1024);
static_assert(int(AccessType::kMaxHeight) == 1 && int(AccessType::kMaxWidth) == 2 &&
              int(AccessType::kMaxLength) == 3 && int(AccessType::kMaxWeight) == 4 &&
              int(AccessType::kTimedDenied) == 7 && int(AccessType::kDestinationAllowed) == 8 &&
              int(AccessType::kMaxAxles) == 9);

namespace {

// Like std::stoul, without its overhead for the hundreds of millions of small numbers we read.
template <typename Int> Int number(const std::string& s) {
  Int value = 0;
  auto [end, error] = std::from_chars(s.data(), s.data() + s.size(), value);
  if (error != std::errc() || end != s.data() + s.size())
    throw std::runtime_error("not a number: '" + s + "'");
  return value;
}

size_t part_count(std::istream& in, const std::string& table) {
  std::string line;
  if (!std::getline(in, line))
    throw std::runtime_error("missing table: " + table);
  const auto parts = number<size_t>(line);
  if (!parts)
    throw std::runtime_error("no parts for table: " + table);
  return parts;
}

// Each text part has a header, then rows with at least one tab, then an empty line.
// EOF inside any part is a hard failure.
template <typename Row>
void read_table(std::istream& in, const std::string& table, const std::string& header, Row row) {
  std::string line;
  const auto parts = part_count(in, table);
  const size_t width = std::count(header.begin(), header.end(), ' ') + 1;
  std::vector<std::string> fields;
  for (size_t part = 0; part < parts; ++part) {
    if (!std::getline(in, line))
      throw std::runtime_error("missing header: " + table);
    std::replace(line.begin(), line.end(), '\t', ' ');
    if (line != header)
      throw std::runtime_error(table + ": unexpected columns: " + line);
    while (true) {
      if (!std::getline(in, line))
        throw std::runtime_error("incomplete part: " + table);
      if (line.empty())
        break;
      fields.clear();
      for (size_t start = 0, tab = 0; tab != std::string::npos; start = tab + 1) {
        tab = line.find('\t', start);
        fields.push_back(line.substr(start, tab == std::string::npos ? tab : tab - start));
      }
      if (fields.size() != width)
        throw std::runtime_error(table + ": bad row: " + line);
      row(fields);
    }
  }
}

// Numeric Arrow buffers from build_manifest.py. No Valhalla struct crosses the pipe.
template <typename T> void read_values(std::istream& in, T* data, size_t count) {
  if (!in.read(reinterpret_cast<char*>(data), sizeof(T) * count))
    throw std::runtime_error("incomplete part: waynodes");
}

template <typename Row> void read_way_nodes(std::istream& in, Row row) {
  static_assert(std::endian::native == std::endian::little && sizeof(double) == 8);
  std::string line;
  const auto parts = part_count(in, "waynodes");
  std::vector<int64_t> way, node;
  std::vector<int32_t> shape, intersection;
  std::vector<double> lon, lat;
  for (size_t part = 0; part < parts; ++part) {
    if (!std::getline(in, line) || line != "waynodes-v1")
      throw std::runtime_error("unexpected waynodes header");
    while (true) {
      uint32_t count;
      read_values(in, &count, 1);
      if (!count)
        break;
      if (count > 1'048'576)
        throw std::runtime_error("oversized waynodes batch");
      auto column = [&](auto& values) {
        values.resize(count);
        read_values(in, values.data(), count);
      };
      column(way);
      column(shape);
      column(node);
      column(lon);
      column(lat);
      column(intersection);
      for (size_t i = 0; i < count; ++i) {
        if (way[i] < 0 || shape[i] < 0 || node[i] < 0 || !(lon[i] >= -180 && lon[i] <= 180) ||
            !(lat[i] >= -90 && lat[i] <= 90) || (intersection[i] != 0 && intersection[i] != 1))
          throw std::runtime_error("invalid waynodes row");
        row(way[i], shape[i], node[i], lon[i], lat[i], intersection[i]);
      }
    }
  }
}

constexpr float kMaxSpeed = kMaxAssumedSpeed;

OSMWay make_way(const std::vector<std::string>& c, OSMData& osmdata) {
  auto flag = [&](int i) { return c[i] == "1"; };
  auto text = [&](int i) { return osmdata.name_offset_map.index(c[i]); };
  OSMWay w(number<uint64_t>(c[0]));
  w.set_name_index(text(1));
  w.set_name_left_index(text(2));
  w.set_name_right_index(text(3));
  w.set_official_name_index(text(4));
  w.set_alt_name_index(text(5));
  w.set_ref_index(text(6));
  w.set_road_class(static_cast<RoadClass>(number<int>(c[7])));
  w.set_use(static_cast<Use>(number<int>(c[8])));
  w.set_link(flag(9));

  const auto f = number<uint32_t>(c[10]), b = number<uint32_t>(c[11]);
  w.set_auto_forward(f & kAutoAccess), w.set_auto_backward(b & kAutoAccess);
  w.set_truck_forward(f & kTruckAccess), w.set_truck_backward(b & kTruckAccess);
  w.set_bus_forward(f & kBusAccess), w.set_bus_backward(b & kBusAccess);
  w.set_taxi_forward(f & kTaxiAccess), w.set_taxi_backward(b & kTaxiAccess);
  w.set_hov_forward(f & kHOVAccess), w.set_hov_backward(b & kHOVAccess);
  w.set_motorcycle_forward(f & kMotorcycleAccess), w.set_motorcycle_backward(b & kMotorcycleAccess);
  w.set_moped_forward(f & kMopedAccess), w.set_moped_backward(b & kMopedAccess);
  w.set_emergency_forward(f & kEmergencyAccess), w.set_emergency_backward(b & kEmergencyAccess);
  w.set_bike_forward(f & kBicycleAccess), w.set_bike_backward(b & kBicycleAccess);
  w.set_pedestrian_forward(f & kPedestrianAccess);
  w.set_pedestrian_backward(b & kPedestrianAccess);
  const uint32_t driving = kVehicularAccess;
  w.set_oneway((f & driving) && !(b & driving));
  w.set_oneway_reverse(!(f & driving) && (b & driving));
  w.set_destination_only(flag(12));
  w.set_destination_only_hgv(flag(13));
  w.set_truck_route(flag(14));

  const float speed_f = std::stof(c[16]), speed_b = std::stof(c[17]), limit = std::stof(c[18]);
  const bool tagged_f = speed_f > 0, tagged_b = speed_b > 0;
  w.set_speed(std::stof(c[15]));
  if (tagged_f && speed_f == speed_b) {
    w.set_tagged_speed(true);
  } else {
    if (tagged_f) {
      w.set_forward_speed(speed_f);
      w.set_forward_tagged_speed(true);
    }
    if (tagged_b) {
      w.set_backward_speed(speed_b);
      w.set_backward_tagged_speed(true);
    }
  }
  if (limit > 0)
    w.set_speed_limit(limit);
  if (const float truck = std::stof(c[19]); truck > 0)
    w.set_truck_speed_forward(std::min(truck, kMaxSpeed));
  if (const float truck = std::stof(c[20]); truck > 0)
    w.set_truck_speed_backward(std::min(truck, kMaxSpeed));

  w.set_surface(static_cast<Surface>(number<int>(c[21])));
  w.set_tunnel(flag(22));
  w.set_bridge(flag(23));
  w.set_indoor(flag(24));
  w.set_layer(number<int>(c[25]));
  w.set_cyclelane_right(static_cast<CycleLane>(number<int>(c[26])));
  w.set_cyclelane_left(static_cast<CycleLane>(number<int>(c[26])));
  w.set_ferry(flag(27));
  w.set_roundabout(flag(28));
  w.set_drive_on_right(flag(29));
  return w;
}

// Valhalla's own opening hours parser. Counts what it cannot represent, such as sunrise.
struct Times {
  std::map<std::string, size_t> unusable;

  // Optional scratch stream for the tile manifest. Text fields are already single TSV fields.
  std::ofstream rejected;

  std::vector<uint64_t> parse(const std::string& during, const char* table, uint64_t way) {
    auto found = get_time_range(during);
    if (found.empty()) {
      ++unusable[during];
      if (rejected.is_open())
        rejected << table << '\t' << way << '\t' << during << '\n';
    }
    return found;
  }
};

void write(std::istream& in, const std::string& out, const char* rejected) {
  OSMData osmdata{};
  Times times;
  if (rejected) {
    times.rejected.exceptions(std::ios::badbit | std::ios::failbit);
    times.rejected.open(rejected);
  }
  size_t complex_count = 0;

  struct Sign {
    uint32_t number, ref, ref_to, street, forward, backward;
  };
  std::unordered_map<uint64_t, Sign> signs;
  read_table(in, "signs", "way_id number ref ref_to street forward backward", [&](const auto& c) {
    auto text = [&](int i) { return osmdata.name_offset_map.index(c[i]); };
    signs[number<uint64_t>(c[0])] = {text(1), text(2), text(3),
                                      text(4), text(5), text(6)};
  });

  struct Point {
    uint8_t control;
    bool forward, backward, minor, tagged_access, is_private;
    NodeType type;
    uint16_t access;
    uint32_t ref, name;
  };
  std::unordered_map<uint64_t, Point> points;
  read_table(in, "points",
             "node_id control forward backward minor type access tagged_access private exit_number "
             "exit_name",
             [&](const auto& c) {
               auto flag = [&](int i) { return c[i] == "1"; };
               points[number<uint64_t>(c[0])] = {number<uint8_t>(c[1]),
                                                 flag(2),
                                                 flag(3),
                                                 flag(4),
                                                 flag(7),
                                                 flag(8),
                                                 static_cast<NodeType>(number<int>(c[5])),
                                                 number<uint16_t>(c[6]),
                                                 osmdata.node_names.index(c[9]),
                                                 osmdata.node_names.index(c[10])};
             });
  auto describe = [&](OSMNode& n) {
    auto it = points.find(n.osmid_);
    if (it == points.end())
      return;
    const Point& p = it->second;
    n.set_type(p.type);
    n.set_access(p.access);
    n.set_tagged_access(p.tagged_access);
    n.set_private_access(p.is_private);
    n.set_ref_index(p.ref);
    n.set_name_index(p.name);
    if (p.control == 1) {
      n.set_traffic_signal(true);
      n.set_forward_signal(p.forward), n.set_backward_signal(p.backward);
    } else if (p.control == 2) {
      n.set_stop_sign(true);
      n.set_forward_stop(p.forward), n.set_backward_stop(p.backward);
    } else if (p.control == 3) {
      n.set_yield_sign(true);
      n.set_forward_yield(p.forward), n.set_backward_yield(p.backward);
    }
    n.set_minor(p.minor);
    n.set_direction(p.control > 1 && (p.forward || p.backward));
  };

  uint64_t max_way_id = 0, max_node_id = 0;
  {
    sequence<OSMWay> ways(out + "ways.bin", true);
    read_table(in, "ways",
               "way_id name name_left name_right official_name alt_name ref road_class use link "
               "modes_forward modes_backward destination destination_truck truck_route speed "
               "speed_forward speed_backward speed_limit truck_forward truck_backward surface "
               "tunnel bridge indoor layer cycle_lane ferry roundabout drive_on_right",
               [&](const auto& c) {
                 OSMWay w = make_way(c, osmdata);
                 if (auto it = signs.find(w.way_id()); it != signs.end()) {
                   w.set_junction_ref_index(it->second.number);
                   w.set_destination_ref_index(it->second.ref);
                   w.set_destination_ref_to_index(it->second.ref_to);
                   w.set_destination_street_index(it->second.street);
                   w.set_destination_forward_index(it->second.forward);
                   w.set_destination_backward_index(it->second.backward);
                 }
                 max_way_id = std::max(max_way_id, w.way_id());
                 ++osmdata.osm_way_count;
                 ways.push_back(w);
               });
  }
  if (!osmdata.osm_way_count)
    throw std::runtime_error("no roads to build");
  if (max_way_id > kMaxOSMWayId)
    throw std::runtime_error("more ways than Valhalla can number");
  {
    // The adapter sorts nodes by way and shape index. Check both keys as we go.
    sequence<OSMWay> ways(out + "ways.bin", false);
    sequence<OSMWayNode> way_nodes(out + "way_nodes.bin", true);
    std::unordered_set<uint64_t> intersections;
    int64_t way_index = -1;
    uint32_t count = 0;
    uint64_t expected_way = 0;
    auto finish_way = [&] {
      if (way_index < 0)
        return;
      auto it = ways[way_index];
      OSMWay w = *it;
      if (count < 2)
        throw std::runtime_error("way needs at least two nodes");
      w.set_node_count(count);
      it = w;
    };
    read_way_nodes(in, [&](uint64_t way_id, uint32_t shape_index, uint64_t node_id,
                           double lon, double lat, bool intersection) {
      if (shape_index == 0) {
        finish_way();
        ++way_index;
        if (way_index >= static_cast<int64_t>(osmdata.osm_way_count))
          throw std::runtime_error("more shapes than ways");
        expected_way = (*ways[way_index]).way_id();
        count = 0;
      }
      if (way_index < 0 || shape_index != count++ || way_id != expected_way)
        throw std::runtime_error("way nodes do not match the ways");
      OSMNode n{node_id};
      n.set_latlng(lon, lat);
      n.access_ = kAllAccess;
      n.intersection_ = intersection;
      describe(n);
      way_nodes.push_back({n, static_cast<uint32_t>(way_index), shape_index});
      ++osmdata.osm_way_node_count;
      // Only intersections are shared between ways.
      const bool first = !intersection || intersections.insert(node_id).second;
      osmdata.osm_node_count += first;
      osmdata.node_count += intersection && first;
      osmdata.edge_count += intersection;
      max_node_id = std::max(max_node_id, node_id);
    });
    finish_way();
    if (way_index + 1 != static_cast<int64_t>(osmdata.osm_way_count))
      throw std::runtime_error("way nodes do not match the ways");
  }
  osmdata.max_changeset_id_ = max_node_id;
  osmdata.max_way_id = max_way_id;
  osmdata.max_node_id = max_node_id;

  read_table(in, "access", "way_id type value modes direction except_destination during",
             [&](const auto& c) {
               OSMAccessRestriction r;
               r.set_type(static_cast<AccessType>(number<int>(c[1])));
               r.set_value(number<uint64_t>(c[2]));
               r.set_modes(number<uint16_t>(c[3]));
               r.set_direction(static_cast<AccessRestrictionDirection>(number<int>(c[4])));
               r.set_except_destination(c[5] == "1");
               const auto way_id = number<uint64_t>(c[0]);
               if (c[6].empty()) {
                 osmdata.access_restrictions.insert({way_id, r});
                 return;
               }
               for (const uint64_t when : times.parse(c[6], "access", way_id)) {
                 r.set_value(when);
                 osmdata.access_restrictions.insert({way_id, r});
               }
             });

  read_table(in, "speeds", "way_id kmh during", [&](const auto& c) {
    for (const uint64_t when : times.parse(c[2], "speeds", number<uint64_t>(c[0]))) {
      ConditionalSpeedLimit limit = {};
      limit.td_ = TimeDomain(when);
      limit.speed_ = std::min<uint32_t>(number<uint32_t>(c[1]), kMaxAssumedSpeed);
      osmdata.conditional_speeds.emplace(number<uint64_t>(c[0]), limit);
    }
  });

  {
    sequence<OSMRestriction> from(out + "complex_from_restrictions.bin", true);
    sequence<OSMRestriction> to(out + "complex_to_restrictions.bin", true);
    read_table(in, "restrictions", "from_way via_node vias to_way modes during", [&](const auto& c) {
      OSMRestriction r{};
      r.set_type(RestrictionType::kNoTurn);
      r.set_from(number<uint64_t>(c[0]));
      r.set_to(number<uint64_t>(c[3]));
      r.set_modes(number<uint32_t>(c[4]));
      if (c[2].empty()) {
        r.set_via(number<uint64_t>(c[1]));
        osmdata.restrictions.insert({r.from(), r});
        return;
      }
      std::vector<uint64_t> vias;
      std::istringstream list(c[2]);
      for (std::string via; std::getline(list, via, ',');)
        vias.push_back(number<uint64_t>(via));
      r.set_vias(vias);
      std::vector<uint64_t> when{0};
      if (!c[5].empty() && (when = times.parse(c[5], "restrictions", r.from())).empty())
        return;
      osmdata.via_set.insert({r.from(), r.to()});
      osmdata.via_set.insert(vias.begin(), vias.end());
      OSMRestriction reverse{};
      reverse.set_from(r.to());
      reverse.set_to(r.from());
      reverse.set_modes(r.modes());
      to.push_back(reverse);
      for (const uint64_t w : when) {
        r.set_time_domain(w);
        from.push_back(r);
      }
      ++complex_count;
    });
  }
  if (in.peek() != std::istream::traits_type::eof() || in.bad())
    throw std::runtime_error("unexpected data or error at end of input");

  // The builder looks these up with a binary search.
  for (const char* file : {"complex_from_restrictions.bin", "complex_to_restrictions.bin"}) {
    sequence<OSMRestriction> s(out + file, false);
    s.sort([](const OSMRestriction& a, const OSMRestriction& b) { return a < b; }, 1);
  }

  // Later stages open these even when there is nothing in them.
  { sequence<OSMAccess> s(out + "access.bin", true); }
  { sequence<OSMNodeLinguistic> s(out + "linguistics_node.bin", true); }
  { sequence<OSMBSSNode> s(out + "bss_nodes.bin", true); }

  osmdata.initialized = true;
  if (!osmdata.write_to_temp_files(out))
    throw std::runtime_error("cannot write Valhalla's temporary files");
  std::cerr << osmdata.osm_way_count << " ways, " << osmdata.node_count << " intersections, "
            << osmdata.restrictions.size() << " simple and " << complex_count
            << " complex turn restrictions, " << osmdata.access_restrictions.size()
            << " access limits, " << signs.size() << " signs, " << points.size()
            << " signals, stops, gates and exits\n";
  if (rejected)
    times.rejected.close();
  for (const auto& [during, n] : times.unusable)
    std::cerr << "ignored " << n << " rule(s): Valhalla cannot represent the time '" << during
              << "'\n";
}

} // namespace

int main(int argc, char** argv) {
  if (argc != 2 && argc != 3) {
    std::cerr << "usage: overture-valhalla-writer <tile_dir> [rejected_times]\n";
    return 2;
  }
  try {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    std::filesystem::create_directories(argv[1]);
    write(std::cin, std::string(argv[1]) + "/", argc == 3 ? argv[2] : nullptr);
  } catch (const std::exception& e) {
    std::cerr << "error: " << e.what() << "\n";
    return 1;
  }
  return 0;
}
