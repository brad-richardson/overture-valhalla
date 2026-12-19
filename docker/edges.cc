// Write out every edge of a Valhalla tile set with what Valhalla knows about it, so that two builds
// can be compared edge by edge (checks/edges.py).
//
//   overture-valhalla-edges valhalla.json OUT_DIR THREADS
//
// Writes OUT_DIR/edges.<thread>.tsv. Each pair of directed edges is written once, from the edge
// whose shape runs forward; access the other way is in `rev`. Shortcuts and transit edges are left
// out. Works on tiles from any build, Valhalla's own from OSM included.
#include <valhalla/baldr/accessrestriction.h>
#include <valhalla/baldr/admininfo.h>
#include <valhalla/baldr/directededge.h>
#include <valhalla/baldr/edgeinfo.h>
#include <valhalla/baldr/graphreader.h>
#include <valhalla/baldr/graphtile.h>
#include <valhalla/baldr/nodeinfo.h>
#include <valhalla/baldr/tilehierarchy.h>
#include <valhalla/config.h>

#include <boost/property_tree/json_parser.hpp>
#include <boost/property_tree/ptree.hpp>

#include <atomic>
#include <cstdio>
#include <iostream>
#include <string>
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

void dump(const boost::property_tree::ptree& config, const std::vector<GraphId>& tiles,
          std::atomic<size_t>& next, const std::string& path) {
  GraphReader reader(config.get_child("mjolnir"));
  FILE* out = std::fopen(path.c_str(), "w");
  std::fprintf(out, "level\tway_id\tlon0\tlat0\tlon1\tlat1\tlength\tclass\tuse\tfwd\trev\tspeed"
                    "\ttruck_speed\tspeed_limit\tsurface\ttoll\ttunnel\tbridge\troundabout\tlink"
                    "\tlanes\tcycle_lane\tbike_network\tsidewalk_left\tsidewalk_right\tdestonly"
                    "\tdestonly_hgv\tnot_thru\ttruck_route\tinternal\tdismount\tuse_sidepath\tlit"
                    "\tdensity\tsign\tlimits\tcountry\tstate\tname\tnames\n");
  for (size_t i; (i = next++) < tiles.size();) {
    graph_tile_ptr tile = reader.GetGraphTile(tiles[i]);
    if (!tile)
      continue;
    const auto base = tile->header()->base_ll();
    for (uint32_t n = 0; n < tile->header()->nodecount(); ++n) {
      const NodeInfo* node = tile->node(n);
      const auto start = node->latlng(base);
      const auto admin = tile->admininfo(node->admin_index());
      for (uint32_t e = node->edge_index(); e < node->edge_index() + node->edge_count(); ++e) {
        const DirectedEdge* edge = tile->directededge(e);
        if (!edge->forward() || edge->is_shortcut() || edge->use() == Use::kTransitConnection ||
            edge->use() == Use::kEgressConnection || edge->use() == Use::kPlatformConnection ||
            edge->bss_connection())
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
        std::fprintf(out,
                     "%u\t%lu\t%.7f\t%.7f\t%.7f\t%.7f\t%u\t%d\t%d\t%u\t%u\t%u\t%u\t%u\t%d\t%d\t%d\t%d"
                     "\t%d\t%d\t%u\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%d\t%u\t%d\t%s\t%s\t%s"
                     "\t%s\t%zu\n",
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
                     clean(names.empty() ? "" : names.front()).c_str(), names.size());
      }
    }
    if (reader.OverCommitted())
      reader.Trim();
  }
  std::fclose(out);
}

} // namespace

int main(int argc, char** argv) {
  if (argc != 4) {
    std::cerr << "usage: overture-valhalla-edges valhalla.json OUT_DIR THREADS\n";
    return 1;
  }
  boost::property_tree::ptree config;
  boost::property_tree::read_json(argv[1], config);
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
                         std::string(argv[2]) + "/edges." + std::to_string(t) + ".tsv");
  for (auto& t : threads)
    t.join();
  return 0;
}
