//! Convert one prepared partition. The Python coordinator owns input verification,
//! receipts, atomic publication and retries. The binary only writes to private staging.
mod convert;
mod geometry;
mod input;
mod names;
mod output;
mod points;
mod rules;
mod way;
use arrow_array::{Array, BooleanArray, StructArray};
use arrow_select::filter::filter_record_batch;
use convert::Worker;
use input::Cell;
use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;
use serde_json::{json, Value};
use std::{env, fs::File, io, path::Path};
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

struct Options {
    drive_on_right: bool,
    cars_on_ferries: bool,
    alternate_names: bool,
}

fn convert(
    source: &Path,
    dir: &Path,
    part: usize,
    first_way: i64,
    first_node: i64,
    options: Options,
) -> Result<convert::Stats> {
    let builder = ParquetRecordBatchReaderBuilder::try_new(File::open(source)?)?;
    let schema = builder.schema().clone();
    let columns = [
        "part",
        "id",
        "source",
        "tile",
        "rank",
        "prohibited_transitions",
        "destinations",
    ];
    let projection = columns
        .iter()
        .map(|key| schema.index_of(key))
        .collect::<std::result::Result<Vec<_>, _>>()?;
    let mut rules = output::writer(
        &dir.join(format!("rules.{part:04}.parquet")),
        schema.project(&projection)?.into(),
    )?;
    let mut batches = Vec::new();
    for batch in builder.with_batch_size(16384).build()? {
        let batch = batch?;
        let projected = batch.project(&projection)?;
        let rows = StructArray::from(batch);
        let mask = BooleanArray::from_iter((0..rows.len()).map(|i| {
            let r = Cell::new(&rows, i);
            r.get("prohibited_transitions").present() || r.get("destinations").present()
        }));
        rules.write(&filter_record_batch(&projected, &mask)?)?;
        batches.push(rows);
    }
    rules.close()?;
    let mut sorted = Vec::new();
    for batch in &batches {
        for i in 0..batch.len() {
            let seg = Cell::new(batch, i);
            if seg.get("part").i64() != part as i64 {
                return Err("misplaced segment".into());
            }
            sorted.push((
                (
                    seg.get("tile").i64(),
                    seg.get("rank").i64(),
                    seg.get("id").text(),
                ),
                seg,
            ));
        }
    }
    sorted.sort_unstable_by_key(|(key, _)| *key);
    let mut worker = Worker {
        node: first_node - 1,
        first_way,
        options,
        stats: Default::default(),
        out: output::Tables::new(dir, part)?,
    };
    for (_, seg) in sorted {
        worker.convert(seg)?;
    }
    worker.out.finish()?;
    Ok(worker.stats)
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [source, target] = args.as_slice() else {
        return Err("private converter; use overture-valhalla convert-part --worker rust".into());
    };
    let request: Value = serde_json::from_reader(io::stdin().lock())?;
    if request["protocol"] != 2 || request["format"] != 3 || request["routing_rules"] != 1 {
        return Err("incompatible worker protocol, Parquet format or routing rules".into());
    }
    let part = request["part"].as_u64().ok_or("missing part")? as usize;
    let first_way = request["first_way"].as_i64().ok_or("missing first_way")?;
    let first_node = request["first_node"].as_i64().ok_or("missing first_node")?;
    let opt = &request["options"];
    let options = Options {
        drive_on_right: opt["drive_on_right"]
            .as_bool()
            .ok_or("missing driving side")?,
        cars_on_ferries: opt["cars_on_ferries"]
            .as_bool()
            .ok_or("missing ferry option")?,
        alternate_names: opt["alternate_names"]
            .as_bool()
            .ok_or("missing name option")?,
    };
    names::digits(
        request["decimal"]
            .as_str()
            .ok_or("missing decimal digits")?,
        request["other"]
            .as_str()
            .ok_or("missing non-decimal digits")?,
    );
    points::number_pattern(
        request["alnum"]
            .as_str()
            .ok_or("missing alphanumeric ranges")?,
    )?;
    let stats = convert(
        Path::new(source),
        Path::new(target),
        part,
        first_way,
        first_node,
        options,
    )?;
    println!(
        "{}",
        json!({
            "protocol": 2,
            "format": 3,
            "routing_rules": 1,
            "version": env!("CARGO_PKG_VERSION"),
            "part": part,
            "sources": stats.sources,
            "counts": {"ways":stats.ways,"size and time limits":stats.limits}
        })
    );
    Ok(())
}
