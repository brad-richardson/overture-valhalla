// Write out every edge of a Valhalla tile set with what Valhalla knows about it, so that two builds
// can be compared edge by edge (checks/edges.py).
//
//   overture-valhalla-edges valhalla.json OUT_DIR THREADS
//
// Writes OUT_DIR/edges.<thread>.tsv. Each pair of directed edges is written once, from the edge
// whose shape runs forward; access the other way is in `rev`. Shortcuts and transit edges are left
// out. node0 and node1 say which edges meet. Works on tiles from any build, Valhalla's own from OSM included.
//
// Also writes OUT_DIR/restrictions.<thread>.tsv, one line for each turn that a restriction
// prohibits. A turn is given by the last two points of the edge it comes from and the first two of
// the edge it goes onto, so the two builds can be compared even where they cut roads differently.
// Valhalla doesn't read a restriction's type when routing: every stored one prohibits its path.
//
// Also writes OUT_DIR/directed.<thread>.tsv, one line for each directed edge with a sign, turn lanes,
// or a signal, stop or yield at its end, given by its first two and last two points in the direction
// it runs; and OUT_DIR/nodes.<thread>.tsv, one line for each node that is more than a plain
// intersection of roads open to all: a gate, bollard, toll booth and the like, a signal, a name, or
// access for only some.
#include <valhalla/baldr/accessrestriction.h>
#include <valhalla/baldr/complexrestriction.h>
#include <valhalla/baldr/admininfo.h>
#include <valhalla/baldr/directededge.h>
#include <valhalla/baldr/edgeinfo.h>
#include <valhalla/baldr/graphreader.h>
#include <valhalla/baldr/graphtile.h>
#include <valhalla/baldr/nodeinfo.h>
#include <valhalla/baldr/sign.h>
#include <valhalla/baldr/signinfo.h>
#include <valhalla/baldr/tilehierarchy.h>
#include <valhalla/config.h>

#include <boost/property_tree/json_parser.hpp>
#include <boost/property_tree/ptree.hpp>

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

using namespace valhalla::baldr;

namespace {

std::string clean(std::string s) {
  for (auto& c : s)
    if (c == '\t' || c == '\n' || c == '\r')
      c = ' ';
  return s;
}

// Signs as type:route number:text, joined with |.
std::string signs_text(const std::vector<SignInfo>& signs) {
  std::string out;
  for (const auto& sign : signs) {
    if (sign.type() == Sign::Type::kLinguistic)
      continue;
    auto text = clean(sign.text());
    std::replace(text.begin(), text.end(), '|', '/');
    out += (out.empty() ? "" : "|") + std::to_string(static_cast<int>(sign.type())) + ":" +
           (sign.is_route_num() ? "1" : "0") + ":" + text;
  }
  return out;
}

// The edge's shape in the direction it runs.
std::vector<valhalla::midgard::PointLL> shape_of(const graph_tile_ptr& tile,
                                                 const DirectedEdge* edge) {
  auto shape = tile->edgeinfo(edge).shape();
  if (!edge->forward())
    std::reverse(shape.begin(), shape.end());
  return shape;
}

// One id for a node, which Valhalla stores once on each level that has roads there. Two roads that
// touch without meeting are two nodes at one place, so places can't tell them apart.
uint64_t node_id(const graph_tile_ptr& tile, GraphId id) {
  uint64_t first = id.value;
  for (const auto& transition : tile->GetNodeTransitions(tile->node(id)))
    first = std::min<uint64_t>(first, transition.endnode().value);
  return first;
}

bool skipped(const DirectedEdge* edge) {
  return edge->is_shortcut() || edge->use() == Use::kTransitConnection ||
         edge->use() == Use::kEgressConnection || edge->use() == Use::kPlatformConnection ||
         edge->bss_connection();
}

// One turn from `from` onto `to`. `kind` is simple (for all vehicles at all times) or complex.
void turn(FILE* out, const char* kind, int type, unsigned modes, bool timed, unsigned vias,
          const graph_tile_ptr& from_tile, const DirectedEdge* from, const graph_tile_ptr& to_tile,
          const DirectedEdge* to) {
  const auto a = shape_of(from_tile, from), b = shape_of(to_tile, to);
  if (a.size() < 2 || b.size() < 2)
    return;
  const auto &p = a[a.size() - 2], &j = a.back(), &k = b.front(), &q = b[1];
  std::fprintf(out, "%s\t%d\t%u\t%d\t%u\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%lu\t%lu\n",
               kind, type, modes, timed, vias, p.lng(), p.lat(), j.lng(), j.lat(), k.lng(), k.lat(),
               q.lng(), q.lat(), static_cast<unsigned long>(from_tile->edgeinfo(from).wayid()),
               static_cast<unsigned long>(to_tile->edgeinfo(to).wayid()));
}

// The turns that `edge`, the directed edge `id`, is the first or last edge of.
void restrictions(FILE* out, GraphReader& reader, const graph_tile_ptr& tile, GraphId id,
                  const DirectedEdge* edge) {
  // Simple: a mask of the local indexes of the edges at the end node that it may not turn onto.
  // Those edges may be on any level, so look at the node on each.
  if (edge->restrictions()) {
    graph_tile_ptr end_tile = tile;
    if (!reader.GetGraphTile(edge->endnode(), end_tile))
      return;
    const NodeInfo* end = end_tile->node(edge->endnode());
    auto onto = [&](const graph_tile_ptr& t, const NodeInfo* node) {
      for (uint32_t i = 0; i < node->edge_count(); ++i) {
        const DirectedEdge* to = t->directededge(node->edge_index() + i);
        if (!skipped(to) && (edge->restrictions() & (1u << to->localedgeidx())))
          turn(out, "simple", -1, 0, false, 0, tile, edge, t, to);
      }
    };
    onto(end_tile, end);
    for (const auto& transition : end_tile->GetNodeTransitions(end)) {
      graph_tile_ptr t = end_tile;
      if (reader.GetGraphTile(transition.endnode(), t))
        onto(t, t->node(transition.endnode()));
    }
  }
  // Complex: kept in the tile of the edge they end on, along with the edge they start from.
  if (edge->end_restriction()) {
    for (const auto& r : tile->GetComplexRestrictions(true, id, kAllAccess)) {
      graph_tile_ptr from_tile = tile;
      if (reader.GetGraphTile(r.from_graphid(), from_tile))
        turn(out, "complex", static_cast<int>(r.type()), r.modes(), r.has_dt(), r.via_count(),
             from_tile, from_tile->directededge(r.from_graphid()), tile, edge);
    }
  }
}

// A directed edge with a sign, turn lanes, or a signal, stop or yield at its end.
void directed(FILE* out, const graph_tile_ptr& tile, uint32_t e, const DirectedEdge* edge) {
  if (!edge->sign() && !edge->turnlanes() && !edge->laneconnectivity() &&
      !edge->traffic_signal() && !edge->stop_sign() && !edge->yield_sign())
    return;
  const auto shape = shape_of(tile, edge);
  if (shape.size() < 2)
    return;
  const auto &s0 = shape[0], &s1 = shape[1], &e0 = shape[shape.size() - 2], &e1 = shape.back();
  std::string lanes;
  if (edge->turnlanes())
    for (const auto mask : tile->turnlanes(e))
      lanes += (lanes.empty() ? "" : ",") + std::to_string(mask);
  const auto signs = edge->sign() ? signs_text(tile->GetSigns(e)) : std::string();
  std::fprintf(out,
               "%lu\t%d\t%d\t%u\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%d\t%d\t%d\t%d\t%s"
               "\t%s\n",
               static_cast<unsigned long>(tile->edgeinfo(edge).wayid()),
               static_cast<int>(edge->classification()), static_cast<int>(edge->use()),
               edge->forwardaccess(), s0.lng(), s0.lat(), s1.lng(), s1.lat(), e0.lng(), e0.lat(),
               e1.lng(), e1.lat(), edge->traffic_signal(), edge->stop_sign(), edge->yield_sign(),
               edge->laneconnectivity(), lanes.c_str(), signs.c_str());
}

void dump(const boost::property_tree::ptree& config, const std::vector<GraphId>& tiles,
          std::atomic<size_t>& next, const std::string& dir, int thread) {
  GraphReader reader(config.get_child("mjolnir"));
  const auto path = dir + "/edges." + std::to_string(thread) + ".tsv";
  const auto turns_path = dir + "/restrictions." + std::to_string(thread) + ".tsv";
  FILE* out = std::fopen(path.c_str(), "w");
  FILE* turns = std::fopen(turns_path.c_str(), "w");
  FILE* directs = std::fopen((dir + "/directed." + std::to_string(thread) + ".tsv").c_str(), "w");
  FILE* nodes = std::fopen((dir + "/nodes." + std::to_string(thread) + ".tsv").c_str(), "w");
  std::fprintf(directs, "way_id\tclass\tuse\taccess\ts0_lon\ts0_lat\ts1_lon\ts1_lat\te0_lon\te0_lat"
                        "\te1_lon\te1_lat\tsignal\tstop\tyield\tlane_connectivity\tturn_lanes\tsigns\n");
  std::fprintf(nodes, "level\tlon\tlat\ttype\taccess\tsignal\ttagged_access\tprivate_access"
                      "\tcash_only_toll\tsigns\n");
  std::fprintf(turns, "kind\ttype\tmodes\ttimed\tvias\tp_lon\tp_lat\tj_lon\tj_lat\tk_lon\tk_lat"
                      "\tq_lon\tq_lat\tfrom_way\tto_way\n");
  std::fprintf(out, "level\tway_id\tlon0\tlat0\tlon1\tlat1\tlength\tclass\tuse\tfwd\trev\tspeed"
                    "\ttruck_speed\tspeed_limit\tsurface\ttoll\ttunnel\tbridge\troundabout\tlink"
                    "\tlanes\tcycle_lane\tbike_network\tsidewalk_left\tsidewalk_right\tdestonly"
                    "\tdestonly_hgv\tnot_thru\ttruck_route\tinternal\tdismount\tuse_sidepath\tlit"
                    "\tdensity\tsign\tlimits\tcountry\tstate\tname\tnames\ts0_lon\ts0_lat"
                    "\ts1_lon\ts1_lat\te0_lon\te0_lat\te1_lon\te1_lat\tshoulder\thov\tindoor"
                    "\tctry_crossing\tsac_scale\tspeed_type\tlayer\tconditional_speeds\trefs"
                    "\tall_names\tnode0\tnode1\n");
  for (size_t i; (i = next++) < tiles.size();) {
    graph_tile_ptr tile = reader.GetGraphTile(tiles[i]);
    if (!tile)
      continue;
    const auto base = tile->header()->base_ll();
    for (uint32_t n = 0; n < tile->header()->nodecount(); ++n) {
      const NodeInfo* node = tile->node(n);
      const auto start = node->latlng(base);
      const auto admin = tile->admininfo(node->admin_index());
      if (node->type() != NodeType::kStreetIntersection || node->traffic_signal() ||
          node->named_intersection() || node->tagged_access() || node->private_access() ||
          node->cash_only_toll() || (node->access() & kVehicularAccess) != kVehicularAccess) {
        const auto signs = node->named_intersection() ? signs_text(tile->GetSigns(n, true)) : "";
        std::fprintf(nodes, "%u\t%.7f\t%.7f\t%d\t%u\t%d\t%d\t%d\t%d\t%s\n", tiles[i].level(),
                     start.lng(), start.lat(), static_cast<int>(node->type()), node->access(),
                     node->traffic_signal(), node->tagged_access(), node->private_access(),
                     node->cash_only_toll(), signs.c_str());
      }
      for (uint32_t e = node->edge_index(); e < node->edge_index() + node->edge_count(); ++e) {
        const DirectedEdge* edge = tile->directededge(e);
        if (skipped(edge))
          continue;
        restrictions(turns, reader, tile, GraphId(tiles[i].tileid(), tiles[i].level(), e), edge);
        directed(directs, tile, e, edge);
        if (!edge->forward())
          continue;
        graph_tile_ptr end_tile = tile;
        if (!reader.GetGraphTile(edge->endnode(), end_tile))
          continue;
        const auto end = end_tile->node(edge->endnode())->latlng(end_tile->header()->base_ll());
        const auto info = tile->edgeinfo(edge);
        std::string limits;
        if (edge->access_restriction()) {
          for (const auto& r : tile->GetAccessRestrictions(e, kAllAccess)) {
            limits += std::to_string(static_cast<int>(r.type())) + ":" + std::to_string(r.value()) +
                      ":" + std::to_string(r.modes()) + ";";
          }
        }
        const auto names = info.GetNames();
        std::string refs, all_names;
        for (const auto& [name, route] : info.GetNames(false)) {
          auto& to = route ? refs : all_names;
          auto text = clean(name);
          std::replace(text.begin(), text.end(), '|', '/');
          to += (to.empty() ? "" : "|") + text;
        }
        // The first two and last two points of the shape, which is never shorter than two.
        const auto& shape = info.shape();
        const auto &s0 = shape[0], &s1 = shape[1], &e0 = shape[shape.size() - 2],
                   &e1 = shape.back();
        std::fprintf(out,
                     "%u\t%lu\t%.7f\t%.7f\t%.7f\t%.7f\t%u\t%d\t%d\t%u\t%u\t%u\t%u\t%u\t%d\t%d\t%d\t%d"
                     "\t%d\t%d\t%u\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%u\t%d\t%s\t%s\t%s"
                     "\t%s\t%zu\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%.6f\t%d\t%d\t%d\t%d\t%d"
                     "\t%d\t%d\t%zu\t%s\t%s\t%llu\t%llu\n",
                     tiles[i].level(), static_cast<unsigned long>(info.wayid()), start.lng(),
                     start.lat(), end.lng(), end.lat(), edge->length(),
                     static_cast<int>(edge->classification()), static_cast<int>(edge->use()),
                     edge->forwardaccess(), edge->reverseaccess(), edge->speed(),
                     edge->truck_speed(), info.speed_limit(), static_cast<int>(edge->surface()),
                     edge->toll(), edge->tunnel(), edge->bridge(), edge->roundabout(), edge->link(),
                     edge->lanecount(), static_cast<int>(edge->cyclelane()), edge->bike_network(),
                     edge->sidewalk_left(), edge->sidewalk_right(), edge->destonly(),
                     edge->destonly_hgv(), edge->not_thru(), edge->truck_route(), edge->internal(),
                     edge->dismount(), edge->use_sidepath(), edge->lit(), edge->density(),
                     edge->sign(), limits.c_str(), clean(admin.country_iso()).c_str(),
                     clean(admin.state_iso()).c_str(),
                     clean(names.empty() ? "" : names.front()).c_str(), names.size(), s0.lng(),
                     s0.lat(), s1.lng(), s1.lat(), e0.lng(), e0.lat(), e1.lng(), e1.lat(),
                     edge->shoulder(), edge->is_hov_only(), edge->indoor(), edge->ctry_crossing(),
                     static_cast<int>(edge->sac_scale()), static_cast<int>(edge->speed_type()),
                     static_cast<int>(info.layer()), info.conditional_speed_limits().size(),
                     refs.c_str(), all_names.c_str(),
                     static_cast<unsigned long long>(
                         node_id(tile, GraphId(tiles[i].tileid(), tiles[i].level(), n))),
                     static_cast<unsigned long long>(node_id(end_tile, edge->endnode())));
      }
    }
    if (reader.OverCommitted())
      reader.Trim();
  }
  std::fclose(out);
  std::fclose(turns);
  std::fclose(directs);
  std::fclose(nodes);
}

// Count the assignments Valhalla actually wrote, including copies at different
// hierarchy levels. No geometry export, cache of node IDs, or mutation of tiles.
void coverage(const boost::property_tree::ptree& config, const std::string& path) {
  GraphReader reader(config.get_child("mjolnir"));
  uint64_t nodes = 0, no_admin = 0, no_zone = 0, keep_right = 0;
  for (const auto& level : TileHierarchy::levels()) {
    for (const auto& id : reader.GetTileSet(level.level)) {
      const auto tile = reader.GetGraphTile(id);
      if (!tile)
        throw std::runtime_error("cannot read tile for coverage check");
      for (uint32_t n = 0; n < tile->header()->nodecount(); ++n) {
        const auto* node = tile->node(n);
        ++nodes;
        no_admin += node->admin_index() == 0;
        no_zone += node->timezone() == 0;
        keep_right += node->drive_on_right();
      }
      if (reader.OverCommitted())
        reader.Trim();
    }
  }
  std::ofstream out;
  out.exceptions(std::ios::failbit | std::ios::badbit);
  out.open(path);
  out << "{\"node_records\":" << nodes << ",\"without_admin\":" << no_admin
      << ",\"without_timezone\":" << no_zone << ",\"drive_on_right\":" << keep_right << "}\n";
  out.close();
}

} // namespace

int main(int argc, char** argv) {
  if (argc != 4) {
    std::cerr << "usage: overture-valhalla-edges valhalla.json OUT_DIR THREADS\n";
    return 1;
  }
  boost::property_tree::ptree config;
  boost::property_tree::read_json(argv[1], config);
  if (std::string_view(argv[2]) == "--coverage") {
    coverage(config, argv[3]);
    return 0;
  }
  std::vector<GraphId> tiles;
  {
    GraphReader reader(config.get_child("mjolnir"));
    for (const auto& level : TileHierarchy::levels())
      for (const auto& id : reader.GetTileSet(level.level))
        tiles.push_back(id);
  }
  std::cerr << tiles.size() << " tiles\n";
  std::atomic<size_t> next{0};
  std::vector<std::thread> threads;
  for (int t = 0; t < std::stoi(argv[3]); ++t)
    threads.emplace_back(dump, std::cref(config), std::cref(tiles), std::ref(next),
                         std::string(argv[2]), t);
  for (auto& t : threads)
    t.join();
  return 0;
}
