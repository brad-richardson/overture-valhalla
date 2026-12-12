// Write the files Valhalla's parseways/parserelations/parsenodes stages would have produced, so
// that `valhalla_build_tiles -s constructedges` can build tiles with no OSM input.
//
// Reads the TSV files from src/overture_valhalla/graph.py. Uses Valhalla's own structs, which are
// internal and change between versions, so this only compiles against the version it was
// written for.

#include <valhalla/baldr/graphconstants.h>
#include <valhalla/config.h>
#include <valhalla/midgard/sequence.h>
#include <valhalla/mjolnir/osmaccess.h>
#include <valhalla/mjolnir/osmdata.h>
#include <valhalla/mjolnir/osmlinguistic.h>
#include <valhalla/mjolnir/osmnodelinguistic.h>
#include <valhalla/mjolnir/osmway.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_set>
#include <vector>

using namespace valhalla::baldr;
using namespace valhalla::mjolnir;
using valhalla::midgard::sequence;

static_assert(std::string_view(VALHALLA_VERSION) == "3.9.3",
              "Valhalla's intermediate structs are internal: check them before changing version");

namespace {

// Calls row(fields) for each line, after checking the header is the one we expect.
template <typename Row> void read_tsv(const std::string& path, const std::string& header, Row row) {
  std::ifstream f(path);
  std::string line;
  if (!std::getline(f, line))
    throw std::runtime_error("cannot read " + path);
  std::replace(line.begin(), line.end(), '\t', ' ');
  if (line != header)
    throw std::runtime_error(path + ": unexpected columns: " + line);
  const size_t width = std::count(header.begin(), header.end(), ' ') + 1;
  std::vector<std::string> fields;
  while (std::getline(f, line)) {
    fields.clear();
    for (size_t start = 0, tab = 0; tab != std::string::npos; start = tab + 1) {
      tab = line.find('\t', start);
      fields.push_back(line.substr(start, tab == std::string::npos ? tab : tab - start));
    }
    if (fields.size() != width)
      throw std::runtime_error(path + ": bad row: " + line);
    row(fields);
  }
  if (f.bad())
    throw std::runtime_error("error reading " + path);
}

OSMWay make_way(const std::vector<std::string>& c, OSMData& osmdata) {
  auto flag = [&](int i) { return c[i] == "1"; };
  OSMWay w(std::stoull(c[0]));
  w.set_name_index(osmdata.name_offset_map.index(c[1]));
  w.set_road_class(static_cast<RoadClass>(std::stoi(c[2])));
  w.set_use(static_cast<Use>(std::stoi(c[3])));
  w.set_link(flag(4));

  // Cars only: every other motor vehicle gets the same access as a car.
  const bool f = flag(5), b = flag(6);
  w.set_auto_forward(f), w.set_auto_backward(b);
  w.set_truck_forward(f), w.set_truck_backward(b);
  w.set_bus_forward(f), w.set_bus_backward(b);
  w.set_taxi_forward(f), w.set_taxi_backward(b);
  w.set_hov_forward(f), w.set_hov_backward(b);
  w.set_motorcycle_forward(f), w.set_motorcycle_backward(b);
  w.set_moped_forward(f), w.set_moped_backward(b);
  w.set_emergency_forward(true), w.set_emergency_backward(true);
  w.set_oneway(f && !b);
  w.set_oneway_reverse(!f && b);
  w.set_pedestrian_forward(flag(7)), w.set_pedestrian_backward(flag(7));

  const float speed_f = std::stof(c[9]), speed_b = std::stof(c[10]), limit = std::stof(c[11]);
  const bool tagged_f = flag(12), tagged_b = flag(13);
  w.set_speed(std::stof(c[8]));
  if (tagged_f && tagged_b && speed_f == speed_b) {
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

  w.set_surface(static_cast<Surface>(std::stoi(c[14])));
  w.set_tunnel(flag(15));
  w.set_bridge(flag(16));
  w.set_destination_only(flag(17));
  w.set_drive_on_right(flag(18));
  return w;
}

void write(const std::string& in, const std::string& out) {
  OSMData osmdata{};
  {
    sequence<OSMWay> ways(out + "ways.bin", true);
    read_tsv(in + "ways.tsv",
             "way_id name road_class use link auto_f auto_b pedestrian speed speed_f speed_b "
             "speed_limit tagged_f tagged_b surface tunnel bridge dest_only drive_on_right",
             [&](const auto& c) {
               OSMWay w = make_way(c, osmdata);
               osmdata.max_way_id = std::max(osmdata.max_way_id, w.way_id());
               ++osmdata.osm_way_count;
               ways.push_back(w);
             });
  }
  if (!osmdata.osm_way_count)
    throw std::runtime_error("no roads to build");
  {
    sequence<OSMWay> ways(out + "ways.bin", false);
    sequence<OSMWayNode> way_nodes(out + "way_nodes.bin", true);
    std::unordered_set<uint64_t> seen, intersections;
    std::vector<uint32_t> node_counts(ways.size(), 0);
    read_tsv(in + "waynodes.tsv", "way_index shape_index node_id lon lat intersection",
             [&](const auto& c) {
               const uint32_t way_index = std::stoul(c[0]);
               const uint64_t node_id = std::stoull(c[2]);
               const bool intersection = c[5] == "1";
               OSMNode n{node_id};
               n.set_latlng(std::stod(c[3]), std::stod(c[4]));
               n.access_ = kAllAccess;
               n.intersection_ = intersection;
               way_nodes.push_back({n, way_index, static_cast<uint32_t>(std::stoul(c[1]))});
               ++node_counts.at(way_index);
               ++osmdata.osm_way_node_count;
               osmdata.osm_node_count += seen.insert(node_id).second;
               osmdata.node_count += intersection && intersections.insert(node_id).second;
               osmdata.edge_count += intersection;
               osmdata.max_node_id = std::max(osmdata.max_node_id, node_id);
             });
    for (size_t i = 0; i < ways.size(); ++i) {
      auto it = ways[i];
      OSMWay w = *it;
      w.set_node_count(node_counts[i]);
      it = w;
    }
  }
  osmdata.max_changeset_id_ = osmdata.max_node_id;

  read_tsv(in + "restrictions.tsv", "from_way via_node to_way modes", [&](const auto& c) {
    OSMRestriction r;
    r.set_type(RestrictionType::kNoTurn);
    r.set_from(std::stoull(c[0]));
    r.set_via(std::stoull(c[1]));
    r.set_to(std::stoull(c[2]));
    r.set_modes(std::stoul(c[3]));
    osmdata.restrictions.insert({r.from(), r});
  });

  // Later stages open these even when there is nothing in them.
  { sequence<OSMAccess> s(out + "access.bin", true); }
  { sequence<OSMRestriction> s(out + "complex_from_restrictions.bin", true); }
  { sequence<OSMRestriction> s(out + "complex_to_restrictions.bin", true); }
  { sequence<OSMNodeLinguistic> s(out + "linguistics_node.bin", true); }
  { sequence<OSMBSSNode> s(out + "bss_nodes.bin", true); }

  osmdata.initialized = true;
  if (!osmdata.write_to_temp_files(out))
    throw std::runtime_error("cannot write Valhalla's temporary files");
  std::cerr << osmdata.osm_way_count << " ways, " << osmdata.node_count << " intersections, "
            << osmdata.restrictions.size() << " turn restrictions\n";
}

} // namespace

int main(int argc, char** argv) {
  if (argc != 3) {
    std::cerr << "usage: overture-valhalla-writer <input_dir> <tile_dir>\n";
    return 2;
  }
  try {
    std::filesystem::create_directories(argv[2]);
    write(std::string(argv[1]) + "/", std::string(argv[2]) + "/");
  } catch (const std::exception& e) {
    std::cerr << "error: " << e.what() << "\n";
    return 1;
  }
  return 0;
}
