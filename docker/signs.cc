// Correct the turns that depend on a stop sign or a signal, in finished tiles.
//
//   overture-valhalla-signs valhalla.json THREADS
//
// Valhalla makes some turns less attractive where the driver has to stop: those across oncoming
// traffic onto another class of road, and from ramp to ramp. Up to 3.9.3 it looks for the sign on the
// edges that leave the junction. An edge's sign is at its far end, so that is the sign for traffic
// leaving the road's other end. This looks where the driver comes from instead:
//
// 1. At the end of the edge they arrive on.
// 2. If there is no sign there, behind the places where that road is only cut in pieces, as by a
//    crosswalk: up to LOOK_BACK metres, and never past a node where another road for cars joins.
//
// Changes nothing but those turns' stop impact, which it takes from Valhalla's own function. Leaves a
// turn alone if its value isn't one that the function gives. Running it again changes nothing.
//
// A signal on a node between two pieces counts for both directions: tiles don't keep which way it
// faces. Nor do they say where on an edge a sign is, so one further back on a long piece counts too.
#include <valhalla/baldr/directededge.h>
#include <valhalla/baldr/graphreader.h>
#include <valhalla/baldr/graphtile.h>
#include <valhalla/baldr/nodeinfo.h>
#include <valhalla/baldr/tilehierarchy.h>
#include <valhalla/mjolnir/util.h>

#include <boost/property_tree/json_parser.hpp>
#include <boost/property_tree/ptree.hpp>

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <exception>
#include <iostream>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

using namespace valhalla::baldr;

namespace {

constexpr uint32_t LOOK_BACK = 30; // metres from the junction

struct Edge {
  GraphId id;
  const DirectedEdge* edge;
};

bool for_cars(const DirectedEdge* edge) {
  return (edge->forwardaccess() | edge->reverseaccess()) & kAutoAccess;
}

bool signed_at_end(const DirectedEdge* edge) {
  return edge->stop_sign() || edge->traffic_signal();
}

// Every edge that leaves a node, on each level that has the node. `keep` holds on to their tiles.
std::vector<Edge> leaving(GraphReader& reader, GraphId id, std::vector<graph_tile_ptr>& keep) {
  std::vector<Edge> edges;
  auto add = [&](GraphId node_id) {
    auto tile = reader.GetGraphTile(node_id);
    if (!tile)
      return;
    keep.push_back(tile);
    const NodeInfo* node = tile->node(node_id);
    for (uint32_t i = 0; i < node->edge_count(); ++i) {
      GraphId edge_id(node_id.tileid(), node_id.level(), node->edge_index() + i);
      const DirectedEdge* edge = tile->directededge(edge_id);
      if (!edge->is_shortcut() && edge->use() != Use::kTransitConnection)
        edges.push_back({edge_id, edge});
    }
  };
  add(id);
  if (keep.empty())
    return edges;
  const auto tile = keep.front();
  for (const auto& transition : tile->GetNodeTransitions(tile->node(id)))
    add(transition.endnode());
  return edges;
}

// Whether someone who arrives at a junction on the edge opposite to `out`, which leaves it, has met a
// sign for it.
bool meets_sign(GraphReader& reader, Edge out) {
  uint32_t distance = 0;
  while (true) {
    graph_tile_ptr tile;
    const DirectedEdge* in = reader.GetOpposingEdge(out.id, tile);
    if (!in)
      return false;
    if (signed_at_end(in))
      return true;
    distance += std::max(1u, out.edge->length()); // never 0, so this ends
    if (distance > LOOK_BACK)
      return false;

    // The node where that piece starts. Go on if the road is only cut there.
    std::vector<graph_tile_ptr> keep;
    std::vector<Edge> roads = leaving(reader, out.edge->endnode(), keep);
    std::erase_if(roads, [](const Edge& e) { return !for_cars(e.edge); });
    if (roads.size() != 2)
      return false;
    const GraphId in_id = reader.GetOpposingEdgeId(out.id);
    if (roads[0].id != in_id && roads[1].id != in_id)
      return false;
    const Edge before = roads[0].id == in_id ? roads[1] : roads[0];
    if (!(before.edge->reverseaccess() & kAutoAccess))
      return false;
    if (keep.front()->node(out.edge->endnode())->traffic_signal())
      return true;
    out = before;
  }
}

// The edges at a junction by their local index, which is how a turn refers to them.
struct Junction {
  std::vector<DirectedEdge> with, without; // as if every road, or none, had a sign
  std::vector<bool> stops;                 // whether each road's drivers really meet one
};

// False if there is nothing to turn onto but the road itself.
bool read_junction(GraphReader& reader, GraphId id, const NodeInfo* node, Junction& at) {
  std::vector<graph_tile_ptr> keep;
  const uint32_t count = node->local_edge_count();
  std::vector<Edge> edges(count, Edge{{}, nullptr});
  for (const auto& e : leaving(reader, id, keep))
    if (e.edge->localedgeidx() < count)
      edges[e.edge->localedgeidx()] = e;
  if (count < 3 || std::ranges::any_of(edges, [](const Edge& e) { return !e.edge; }))
    return false;
  at.with.clear(), at.without.clear(), at.stops.clear();
  for (const auto& e : edges) {
    at.stops.push_back((e.edge->reverseaccess() & kAutoAccess) && meets_sign(reader, e));
    for (auto [list, sign] : {std::pair{&at.with, true}, {&at.without, false}}) {
      list->push_back(*e.edge);
      list->back().set_stop_sign(sign);
      list->back().set_traffic_signal(sign);
    }
  }
  return true;
}

struct Counts {
  std::atomic<size_t> next{0}, turns{0}, left_alone{0};
};

void correct(const boost::property_tree::ptree& config, const std::vector<GraphId>& tiles,
             Counts& counts) {
  GraphReader reader(config.get_child("mjolnir"));
  const std::string dir = config.get<std::string>("mjolnir.tile_dir");
  valhalla::mjolnir::enhancer_stats stats{};
  Junction at;
  for (size_t t; (t = counts.next++) < tiles.size();) {
    const auto tile = reader.GetGraphTile(tiles[t]);
    if (!tile)
      throw std::runtime_error("cannot read tile " + std::to_string(tiles[t].value));
    // Other threads may read a tile while it is written, but never what is written.
    std::vector<std::pair<long, DirectedEdge>> changed;
    const char* start = reinterpret_cast<const char*>(tile->header());
    for (uint32_t n = 0; n < tile->header()->nodecount(); ++n) {
      const NodeInfo* node = tile->node(n);
      if (!read_junction(reader, GraphId(tiles[t].tileid(), tiles[t].level(), n), node, at))
        continue;
      const uint32_t from = std::min(node->local_edge_count(), kNumberOfEdgeTransitions);
      for (uint32_t i = 0; i < node->edge_count(); ++i) { // shortcuts too: they are turned onto
        const DirectedEdge* edge = tile->directededge(node->edge_index() + i);
        const uint32_t to = edge->localedgeidx();
        if (to >= from || edge->use() == Use::kTransitConnection)
          continue;
        DirectedEdge with = at.with[to], without = at.without[to], now = *edge;
        valhalla::mjolnir::ProcessEdgeTransitions(to, with, at.with.data(), at.with.size(), *node,
                                                  stats);
        valhalla::mjolnir::ProcessEdgeTransitions(to, without, at.without.data(),
                                                  at.without.size(), *node, stats);
        bool differs = false;
        for (uint32_t f = 0; f < from; ++f) {
          const uint32_t stop = with.stopimpact(f), go = without.stopimpact(f);
          if (stop == go)
            continue;
          if (now.stopimpact(f) != stop && now.stopimpact(f) != go) {
            ++counts.left_alone;
            continue;
          }
          const uint32_t value = at.stops[f] ? stop : go;
          if (value != now.stopimpact(f)) {
            now.set_stopimpact(f, value);
            differs = true;
            ++counts.turns;
          }
        }
        if (differs)
          changed.emplace_back(reinterpret_cast<const char*>(edge) - start, now);
      }
    }
    if (!changed.empty()) {
      const std::string path = dir + "/" + GraphTile::FileSuffix(tiles[t]);
      FILE* file = std::fopen(path.c_str(), "r+b");
      bool good = file;
      for (const auto& [offset, edge] : changed)
        good = good && !std::fseek(file, offset, SEEK_SET) &&
               std::fwrite(&edge, sizeof edge, 1, file) == 1;
      if (file)
        good = !std::fclose(file) && good;
      if (!good)
        throw std::runtime_error("cannot write " + path);
    }
    if (reader.OverCommitted())
      reader.Trim();
  }
}

} // namespace

int main(int argc, char** argv) {
  if (argc != 3) {
    std::cerr << "usage: overture-valhalla-signs valhalla.json THREADS\n";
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
  Counts counts;
  std::mutex lock;
  std::string error;
  std::vector<std::thread> threads;
  for (int t = 0; t < std::max(1, std::stoi(argv[2])); ++t)
    threads.emplace_back([&] {
      try {
        correct(config, tiles, counts);
      } catch (const std::exception& e) {
        std::lock_guard<std::mutex> guard(lock);
        error = e.what();
      }
    });
  for (auto& t : threads)
    t.join();
  if (!error.empty()) {
    std::cerr << "signs: " << error << "\n";
    return 1;
  }
  std::cerr << "signs: " << counts.turns << " turns corrected, " << counts.left_alone
            << " left alone\n";
  return 0;
}
