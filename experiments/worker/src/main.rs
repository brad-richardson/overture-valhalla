//! Opt-in prototype for a single prepared Overture segment partition.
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
use sha2::{Digest, Sha256};
use std::{
    env,
    fs::{self, File},
    io,
    path::Path,
};
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

struct Options {
    drive_on_right: bool,
    cars_on_ferries: bool,
    alternate_names: bool,
}

fn digest(path: &Path) -> Result<String> {
    let mut hash = Sha256::new();
    io::copy(&mut File::open(path)?, &mut hash)?;
    Ok(format!("{:x}", hash.finalize()))
}

fn convert(
    source: &Path,
    dir: &Path,
    part: usize,
    parts: usize,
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
    let span = (1i64 << 32) / parts as i64;
    let mut worker = Worker {
        node: (1i64 << 62) + ((part as i64) << 40),
        first_way: part as i64 * span + 1,
        options,
        stats: Default::default(),
        out: output::Tables::new(dir, part)?,
    };
    for (_, seg) in sorted {
        worker.convert(seg)?;
    }
    if worker.stats.ways > span || worker.first_way + worker.stats.ways > 1i64 << 32 {
        return Err("way ID overflow".into());
    }
    worker.out.finish()?;
    Ok(worker.stats)
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args().collect();
    if args.len() != 4 {
        return Err("usage: ov-worker PLAN PART CACHE".into());
    }
    let (plan, part, cache) = (
        Path::new(&args[1]),
        args[2].parse::<usize>()?,
        Path::new(&args[3]),
    );
    let raw = fs::read(plan.join("plan.json"))?;
    let checkpoint = format!("{:x}", Sha256::digest(&raw));
    if fs::read_to_string(plan.join("complete"))? != checkpoint {
        return Err("incomplete checkpoint".into());
    }
    let data: Value = serde_json::from_slice(&raw)?;
    let parts = data["parts"].as_u64().ok_or("missing parts")? as usize;
    if data["format"] != 2 || part >= parts {
        return Err("expected a format 2 checkpoint and valid part".into());
    }
    // Only the prepared schema and conversion rules at d4e6794 were ported.
    if data["origin"]["python_source_sha256"]
        != "4c7ace5c627c68a2f8e07a724827d7e92145edb1bd5b8c8e471bc9af29a14119"
    {
        return Err("checkpoint needs the study checkout".into());
    }
    let file = format!("segments.{part:04}.parquet");
    let source = plan.join(&file);
    if data["files"][&file] != digest(&source)? {
        return Err("damaged input".into());
    }
    let opt = &data["origin"]["options"];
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
    fs::create_dir_all(cache)?;
    let (prepared, output) = (plan.canonicalize()?, cache.canonicalize()?);
    if prepared.starts_with(&output) || output.starts_with(&prepared) {
        return Err("use a cache separate from the checkpoint".into());
    }
    let target = cache.join(format!("{part:04}"));
    if target.exists() {
        return Err("use a fresh experimental cache".into());
    }
    let tmp = cache.join(format!(".part-{part}-{}", std::process::id()));
    fs::create_dir(&tmp)?;
    let stats = convert(&source, &tmp, part, parts, options)?;
    let mut files = serde_json::Map::new();
    for entry in fs::read_dir(&tmp)? {
        let path = entry?.path();
        files.insert(
            path.file_name().unwrap().to_str().unwrap().into(),
            digest(&path)?.into(),
        );
    }
    let meta = json!({"part":part,"checkpoint":checkpoint,"files":files,"sources":stats.sources,
        "experimental_worker":"rust","counts":{"ways":stats.ways,"size and time limits":stats.limits}});
    let raw = serde_json::to_vec_pretty(&meta)?;
    fs::write(tmp.join("plan.json"), &raw)?;
    fs::write(tmp.join("complete"), format!("{:x}", Sha256::digest(&raw)))?;
    fs::rename(tmp, target)?;
    Ok(())
}
