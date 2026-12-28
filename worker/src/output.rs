//! Emit the same tables as records.py, with bounded Arrow batches.
use crate::Result;
use arrow_array::{builder::*, RecordBatch};
use arrow_schema::{DataType, Field, Schema, SchemaRef};
use parquet::{
    arrow::ArrowWriter,
    basic::{Compression, ZstdLevel},
    file::properties::WriterProperties,
};
use std::{fs::File, path::Path, sync::Arc};

const GROUP: usize = 16384;
pub fn writer(path: &Path, schema: SchemaRef) -> Result<ArrowWriter<File>> {
    let props = WriterProperties::builder()
        .set_compression(Compression::ZSTD(ZstdLevel::try_new(3)?))
        .set_max_row_group_size(GROUP)
        // Coordinates and source IDs rarely repeat. Monotone way IDs fit small deltas.
        .set_column_dictionary_enabled("segment_id".into(), false)
        .set_column_dictionary_enabled("way_id".into(), false)
        .set_column_encoding(
            "way_id".into(),
            parquet::basic::Encoding::DELTA_BINARY_PACKED,
        )
        .set_column_dictionary_enabled("node_id".into(), false)
        .set_column_dictionary_enabled("lon".into(), false)
        .set_column_dictionary_enabled("lat".into(), false)
        .build();
    Ok(ArrowWriter::try_new(
        File::create_new(path)?,
        schema,
        Some(props),
    )?)
}

pub enum Value<'a> {
    Long(i64),
    Int(i32),
    Text(&'a str),
    Optional(Option<&'a str>),
    Float(f64),
    Bit(bool),
}
use Value::*;

pub struct Table {
    writer: ArrowWriter<File>,
    schema: SchemaRef,
    cols: Vec<Box<dyn ArrayBuilder>>,
    n: usize,
}
impl Table {
    fn new(path: &Path, spec: &str) -> Result<Self> {
        let fields = spec
            .split_whitespace()
            .map(|key| {
                let (name, ty) = key.split_once(':').unwrap_or((key, "int"));
                let data = match ty {
                    "int" => DataType::Int32,
                    "long" => DataType::Int64,
                    "text" => DataType::Utf8,
                    "float" => DataType::Float64,
                    "bool" => DataType::Boolean,
                    _ => unreachable!(),
                };
                Field::new(name, data, true)
            })
            .collect::<Vec<_>>();
        let cols = fields
            .iter()
            .map(|f| make_builder(f.data_type(), 256))
            .collect();
        let schema = Arc::new(Schema::new(fields));
        Ok(Self {
            writer: writer(path, schema.clone())?,
            schema,
            cols,
            n: 0,
        })
    }
    pub fn row<'a>(&mut self, values: impl IntoIterator<Item = Value<'a>>) -> Result<()> {
        let mut values = values.into_iter();
        for col in &mut self.cols {
            let b = col.as_any_mut();
            match values.next().unwrap() {
                Long(v) => b.downcast_mut::<Int64Builder>().unwrap().append_value(v),
                Int(v) => b.downcast_mut::<Int32Builder>().unwrap().append_value(v),
                Float(v) => b.downcast_mut::<Float64Builder>().unwrap().append_value(v),
                Bit(v) => b.downcast_mut::<BooleanBuilder>().unwrap().append_value(v),
                Text(v) => b.downcast_mut::<StringBuilder>().unwrap().append_value(v),
                Optional(v) => b.downcast_mut::<StringBuilder>().unwrap().append_option(v),
            }
        }
        assert!(values.next().is_none());
        self.n += 1;
        if self.n == GROUP {
            self.flush()?;
        }
        Ok(())
    }
    fn flush(&mut self) -> Result<()> {
        if self.n != 0 {
            let arrays = self.cols.iter_mut().map(|c| c.finish()).collect();
            self.writer
                .write(&RecordBatch::try_new(self.schema.clone(), arrays)?)?;
            self.n = 0;
        }
        Ok(())
    }
    fn finish(mut self) -> Result<()> {
        self.flush()?;
        self.writer.close()?;
        Ok(())
    }
}

macro_rules! tables {
    ($($table:ident : $schema:literal),+ $(,)?) => {
        pub struct Tables { $(pub $table:Table),+ }
        impl Tables {
            pub fn new(dir:&Path,part:usize)->Result<Self>{
                Ok(Self{ $($table:Table::new(&dir.join(format!("{}.{part:04}.parquet",stringify!($table))),$schema)?),+ })
            }
            pub fn finish(self)->Result<()>{
                $(self.$table.finish()?;)+
                Ok(())
            }
        }
    }
}
tables! {
    ways:"way_id:long name:text name_left:text name_right:text official_name:text alt_name:text
        ref:text road_class use link modes_forward modes_backward destination destination_truck
        truck_route speed speed_forward speed_backward speed_limit truck_forward truck_backward
        surface tunnel bridge indoor layer cycle_lane ferry roundabout drive_on_right segment_id:text source:text from_frac:float to_frac:float",
    waynodes:"way_id:long shape_index node_id:long lon:float lat:float intersection",
    points:"node_id:long control forward backward minor type access tagged_access private
        exit_number:text exit_name:text",
    access:"way_id:long type value:long modes direction except_destination during:text rule_index",
    speeds:"way_id:long kmh during:text rule_index",

    skipped:"segment_id:text source:text reason:text",
    inferences:"segment_id:text source:text reason:text",
    pieces:"segment_id:text way_id:long start_connector:text end_connector:text
        from_frac:float to_frac:float car_forward:bool car_backward:bool",
    branches:"node_id:long way_id:long leaves:bool bearing:float link:bool exit_left:text exit_right:text segment_id:text source:text",
}
