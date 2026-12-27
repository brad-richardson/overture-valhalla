//! Borrow nested Arrow values in place. Sorting row references keeps wide
//! geometry and rule arrays in their original record batches.
use arrow_array::{
    Array, BinaryArray, BooleanArray, Float64Array, Int32Array, Int64Array, ListArray, MapArray,
    StringArray, StructArray, UInt64Array,
};
use arrow_schema::DataType;

#[derive(Clone, Copy, Default)]
pub struct Cell<'a>(Option<(&'a dyn Array, usize)>);

impl<'a> Cell<'a> {
    pub fn new(a: &'a dyn Array, i: usize) -> Self {
        Self((!a.is_null(i)).then_some((a, i)))
    }
    // A map entry can be present with a null value.
    pub fn map_entry(self, key: &str) -> Option<Self> {
        let (a, i) = self.0?;
        let map = a.as_any().downcast_ref::<MapArray>()?;
        let o = map.value_offsets();
        let keys = map.keys().as_any().downcast_ref::<StringArray>().unwrap();
        (o[i] as usize..o[i + 1] as usize)
            .find(|&j| keys.value(j) == key)
            .map(|j| Self::new(map.values().as_ref(), j))
    }
    pub fn get(self, key: &str) -> Self {
        let Some((a, i)) = self.0 else {
            return Self(None);
        };
        if a.as_any().is::<MapArray>() {
            return self.map_entry(key).unwrap_or_default();
        }
        let s = a.as_any().downcast_ref::<StructArray>().unwrap();
        Self::new(
            s.column_by_name(key)
                .unwrap_or_else(|| panic!("missing input field {key}"))
                .as_ref(),
            i,
        )
    }
    pub fn is_null(self) -> bool {
        self.0.is_none()
    }
    pub fn present(self) -> bool {
        match self.0.map(|(a, _)| a.data_type()) {
            None => false,
            Some(DataType::List(_)) => self.items().next().is_some(),
            Some(DataType::Utf8) => !self.text().is_empty(),
            Some(DataType::Boolean) => self.flag(),
            Some(DataType::Float64) => self.float() != 0.,
            Some(DataType::Int32 | DataType::Int64 | DataType::UInt64) => self.i64() != 0,
            _ => true,
        }
    }
    pub fn items(self) -> impl DoubleEndedIterator<Item = Self> + 'a {
        self.0.into_iter().flat_map(|(a, i)| {
            let list = a.as_any().downcast_ref::<ListArray>().unwrap();
            let o = list.value_offsets();
            (o[i] as usize..o[i + 1] as usize).map(move |j| Self::new(list.values().as_ref(), j))
        })
    }
    pub fn text(self) -> &'a str {
        self.0.map_or("", |(a, i)| {
            a.as_any().downcast_ref::<StringArray>().unwrap().value(i)
        })
    }
    pub fn blob(self) -> &'a [u8] {
        let (a, i) = self.0.unwrap();
        a.as_any().downcast_ref::<BinaryArray>().unwrap().value(i)
    }
    pub fn flag(self) -> bool {
        self.0
            .is_some_and(|(a, i)| a.as_any().downcast_ref::<BooleanArray>().unwrap().value(i))
    }
    pub fn i64(self) -> i64 {
        self.0.map_or(0, |(a, i)| match a.data_type() {
            DataType::Int64 => a.as_any().downcast_ref::<Int64Array>().unwrap().value(i),
            DataType::UInt64 => {
                i64::try_from(a.as_any().downcast_ref::<UInt64Array>().unwrap().value(i)).unwrap()
            }
            DataType::Int32 => a
                .as_any()
                .downcast_ref::<Int32Array>()
                .unwrap()
                .value(i)
                .into(),
            dtype => panic!("expected integer, got {dtype}"),
        })
    }
    pub fn float(self) -> f64 {
        self.0.map_or(0., |(a, i)| match a.data_type() {
            DataType::Float64 => a.as_any().downcast_ref::<Float64Array>().unwrap().value(i),
            _ => self.i64() as f64,
        })
    }
    pub fn covers(self, t: f64) -> bool {
        let mut at = self.get("between").items();
        let Some(start) = at.next() else { return true };
        start.float() <= t && t <= at.next().unwrap().float()
    }
}
