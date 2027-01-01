//! Immutable native schema nodes, Python construction, and GC integration.

mod checks;
mod evaluate;
mod json;
mod kind;

use std::collections::HashSet;

use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyInt, PyString, PyTuple, PyType};

use crate::errors::ErrorTemplate;
use crate::runtime::Context;

use checks::build_error_template;
use json::parse_json_value;

pub(crate) use checks::{
    evaluate_string_bool, interpret_super_refine, read_field, select_discriminated_branch,
};
pub(crate) use evaluate::{
    FLAG_HAS_DEFAULT, FLAG_HAS_DEFAULT_NODE, FLAG_IS_INITVAR, assemble_instance, is_primitive_kind,
    missing_default_error, resolve_default,
};
pub(crate) use kind::{JsonFast, Kind};

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum UnknownKeys {
    Strip,
    Strict,
    Passthrough,
    Catchall,
}

#[pyclass(module = "zodish._native")]
pub(crate) struct NativeSchema {
    pub(crate) kind: Kind,
    pub(crate) children: Vec<Py<NativeSchema>>,
    pub(crate) args: Vec<Py<PyAny>>,
    pub(crate) unknown_keys: UnknownKeys,
    json_fast: bool,
    // Conservative capability bit: lazy subtrees are treated as async until
    // their factory resolves. Argument schema edges (object catchall, record
    // key, tuple rest) are included so fast-path selection cannot skip them.
    pub(crate) has_async: bool,
    error_template: Option<ErrorTemplate>,
}

#[pymethods]
impl NativeSchema {
    #[new]
    fn new(
        py: Python<'_>,
        kind: &str,
        children: Vec<Py<Self>>,
        args: Vec<Py<PyAny>>,
    ) -> PyResult<Self> {
        let kind = Kind::from_name(kind, children.len(), args.len())?;
        let mut unknown_keys = UnknownKeys::Strip;
        if matches!(kind, Kind::Object) {
            let keys = args[0].bind(py).cast::<PyTuple>()?;
            let input_keys = args[3].bind(py).cast::<PyTuple>()?;
            let input_aliases = args[4].bind(py).cast::<PyTuple>()?;
            let aliases_valid = input_aliases.iter().all(|names| {
                names.cast::<PyTuple>().is_ok_and(|names| {
                    !names.is_empty() && names.iter().all(|name| name.is_instance_of::<PyString>())
                })
            });
            let policy: String = args[1].bind(py).extract()?;
            let catchall = args[2].bind(py);
            let aliases_canonical =
                input_aliases
                    .iter()
                    .zip(input_keys.iter())
                    .all(|(names, input_key)| {
                        names
                            .cast::<PyTuple>()
                            .ok()
                            .and_then(|names| names.iter().next())
                            .is_some_and(|first| first.eq(&input_key).unwrap_or(false))
                    });
            let seen_aliases = pyo3::types::PySet::empty(py)?;
            let mut unique_aliases = true;
            if aliases_canonical {
                for names in input_aliases.iter() {
                    let Ok(names) = names.cast::<PyTuple>() else {
                        unique_aliases = false;
                        break;
                    };
                    for name in names.iter() {
                        if seen_aliases.contains(&name)? {
                            unique_aliases = false;
                        }
                        seen_aliases.add(&name)?;
                    }
                }
            }
            if keys.len() != children.len()
                || input_keys.len() != children.len()
                || input_aliases.len() != children.len()
                || !aliases_valid
                || !aliases_canonical
                || !unique_aliases
                || keys.iter().any(|key| !key.is_instance_of::<PyString>())
                || input_keys
                    .iter()
                    .any(|key| !key.is_instance_of::<PyString>())
                || !matches!(
                    policy.as_str(),
                    "strip" | "strict" | "passthrough" | "catchall"
                )
                || (policy == "catchall" && !catchall.is_instance_of::<Self>())
                || (policy != "catchall" && !catchall.is_none())
            {
                return Err(PyValueError::new_err("Invalid native object shape"));
            }
            unknown_keys = match policy.as_str() {
                "strip" => UnknownKeys::Strip,
                "strict" => UnknownKeys::Strict,
                "passthrough" => UnknownKeys::Passthrough,
                "catchall" => UnknownKeys::Catchall,
                _ => unreachable!(),
            };
        }
        if matches!(kind, Kind::Record | Kind::Tuple) {
            let extra = args[0].bind(py);
            if !extra.is_none() && !extra.is_instance_of::<Self>() {
                return Err(PyValueError::new_err("Invalid native container schema"));
            }
        }
        if matches!(kind, Kind::ExactInstance | Kind::NativeEnum)
            && !args[0].bind(py).is_instance_of::<PyType>()
        {
            return Err(PyValueError::new_err("Invalid native type schema"));
        }
        if matches!(kind, Kind::Coerce) {
            let target: String = args[0].bind(py).extract()?;
            if !matches!(target.as_str(), "string" | "number" | "integer" | "boolean") {
                return Err(PyValueError::new_err("Invalid coercion target"));
            }
        }
        if matches!(kind, Kind::StringBool) {
            let truthy = args[0].bind(py).cast::<PyTuple>()?;
            let falsy = args[1].bind(py).cast::<PyTuple>()?;
            if truthy
                .iter()
                .chain(falsy.iter())
                .any(|value| !value.is_instance_of::<PyString>())
                || !args[2].bind(py).is_instance_of::<PyBool>()
            {
                return Err(PyValueError::new_err(
                    "Invalid native stringbool configuration",
                ));
            }
        }
        if matches!(kind, Kind::Enum) {
            let choices = args[0].bind(py).cast::<PyTuple>()?;
            if choices.is_empty() {
                return Err(PyValueError::new_err(
                    "Enum must contain at least one value",
                ));
            }
        }
        if matches!(kind, Kind::DiscriminatedUnion) {
            let key = args[0].bind(py);
            let options = args[1].bind(py).cast::<PyTuple>()?;
            if !key.is_instance_of::<PyString>()
                || options.is_empty()
                || options.len() != children.len()
                || options
                    .iter()
                    .any(|option| !option.is_instance_of::<PyString>())
            {
                return Err(PyValueError::new_err(
                    "Invalid native discriminated union options",
                ));
            }
            let mut seen = HashSet::new();
            for option in options.iter() {
                let option: String = option.extract()?;
                if !seen.insert(option) {
                    return Err(PyValueError::new_err(
                        "Invalid native discriminated union options",
                    ));
                }
            }
        }
        if matches!(kind, Kind::DataclassDecode) {
            let valid = (|| {
                if !args[0].bind(py).is_instance_of::<PyType>() {
                    return false;
                }
                let tuples = [
                    args[1].bind(py).cast::<PyTuple>(),
                    args[2].bind(py).cast::<PyTuple>(),
                    args[3].bind(py).cast::<PyTuple>(),
                    args[4].bind(py).cast::<PyTuple>(),
                    args[5].bind(py).cast::<PyTuple>(),
                    args[7].bind(py).cast::<PyTuple>(),
                    args[8].bind(py).cast::<PyTuple>(),
                    args[9].bind(py).cast::<PyTuple>(),
                    args[10].bind(py).cast::<PyTuple>(),
                ];
                let [
                    Ok(names),
                    Ok(flags),
                    Ok(default_values),
                    Ok(default_factories),
                    Ok(non_init_names),
                    Ok(non_init_default_values),
                    Ok(non_init_default_factories),
                    Ok(input_names),
                    Ok(input_aliases),
                ] = tuples
                else {
                    return false;
                };
                names.len() == flags.len()
                    && names.len() == default_values.len()
                    && names.len() == default_factories.len()
                    && names.len() == input_names.len()
                    && names.len() == input_aliases.len()
                    && input_aliases.iter().all(|names| {
                        names.cast::<PyTuple>().is_ok_and(|names| {
                            !names.is_empty()
                                && names.iter().all(|name| name.is_instance_of::<PyString>())
                        })
                    })
                    && non_init_names.len() == non_init_default_values.len()
                    && non_init_names.len() == non_init_default_factories.len()
                    && children.len() == 2 * names.len() + non_init_names.len()
                    && args[6].bind(py).is_instance_of::<PyBool>()
                    && names
                        .iter()
                        .chain(non_init_names.iter())
                        .chain(input_names.iter())
                        .all(|name| name.is_instance_of::<PyString>())
                    && flags.iter().all(|flag| flag.is_instance_of::<PyInt>())
            })();
            if !valid {
                return Err(PyValueError::new_err(
                    "Invalid native dataclass decode shape",
                ));
            }
        }
        if matches!(kind, Kind::DataclassEncode) {
            let valid = args[0].bind(py).is_instance_of::<PyType>()
                && match (
                    args[1].bind(py).cast::<PyTuple>(),
                    args[2].bind(py).cast::<PyTuple>(),
                ) {
                    (Ok(names), Ok(output_names)) => {
                        names.len() == children.len()
                            && names.len() == output_names.len()
                            && names
                                .iter()
                                .chain(output_names.iter())
                                .all(|name| name.is_instance_of::<PyString>())
                    }
                    _ => false,
                };
            if !valid {
                return Err(PyValueError::new_err(
                    "Invalid native dataclass encode shape",
                ));
            }
        }
        let json_fast = match kind.spec().json_fast {
            JsonFast::Always => true,
            JsonFast::InheritFirstChild => children
                .first()
                .map(|child| child.try_borrow(py).map(|child| child.json_fast))
                .transpose()
                .map_err(PyErr::from)?
                .unwrap_or(false),
            JsonFast::ObjectFields => {
                let mut all_fast = true;
                for child in &children {
                    if !child.try_borrow(py).map_err(PyErr::from)?.json_fast {
                        all_fast = false;
                        break;
                    }
                }
                let aliases_fast = matches!(kind, Kind::Object)
                    && args[4]
                        .bind(py)
                        .cast::<PyTuple>()
                        .map_err(PyErr::from)?
                        .iter()
                        .all(|names| names.cast::<PyTuple>().is_ok_and(|names| names.len() == 1));
                matches!(unknown_keys, UnknownKeys::Strip | UnknownKeys::Strict)
                    && all_fast
                    && aliases_fast
            }
            JsonFast::Never => false,
        };
        // Schema edges stored in arguments (object catchall, record key, tuple
        // rest) also determine async capability. Lazy factories are unknown
        // until evaluation, so treat their subtrees conservatively.
        let mut has_async = kind.spec().async_leaf
            || children
                .iter()
                .any(|child| child.try_borrow(py).is_ok_and(|child| child.has_async));
        if !has_async {
            for arg in &args {
                let arg = arg.bind(py);
                if arg.is_instance_of::<Self>() {
                    if let Ok(node) = arg.extract::<PyRef<'_, Self>>() {
                        if node.has_async {
                            has_async = true;
                            break;
                        }
                    }
                }
            }
        }
        let error_template = build_error_template(py, kind, &children, &args)
            .ok()
            .flatten();
        Ok(Self {
            kind,
            children,
            args,
            unknown_keys,
            json_fast,
            has_async,
            error_template,
        })
    }

    #[getter]
    fn kind(&self) -> &'static str {
        self.kind.name()
    }

    #[getter]
    fn has_async(&self) -> bool {
        self.has_async
    }

    #[getter]
    fn children(&self, py: Python<'_>) -> PyResult<Py<PyTuple>> {
        Ok(PyTuple::new(py, self.children.iter().map(|child| child.clone_ref(py)))?.unbind())
    }

    #[getter]
    fn args(&self, py: Python<'_>) -> PyResult<Py<PyTuple>> {
        Ok(PyTuple::new(py, self.args.iter().map(|arg| arg.clone_ref(py)))?.unbind())
    }

    #[pyo3(signature = (value, missing, issue_type, error_type, context=None))]
    pub(crate) fn parse<'py>(
        &self,
        py: Python<'py>,
        value: Bound<'py, PyAny>,
        missing: Bound<'py, PyAny>,
        issue_type: Bound<'py, PyAny>,
        error_type: Bound<'py, PyAny>,
        context: Option<Bound<'py, PyAny>>,
    ) -> PyResult<Py<PyAny>> {
        let callback_context = context.unwrap_or_else(|| py.None().bind(py).clone());
        let ctx = Context::new(py, missing, issue_type, error_type, callback_context);
        self.validate(&ctx, &value, &mut Vec::new(), 0)
            .map_err(|error| ctx.make_exception(error))
    }

    fn parse_json(&self, py: Python<'_>, data: Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
        let parsed = if self.json_fast {
            match parse_json_value(&data)? {
                Some(value) => self.validate_json_fast(py, &value, 0)?,
                None => None,
            }
        } else {
            None
        };
        match parsed {
            Some(value) => Ok((true, value).into_pyobject(py)?.into_any().unbind()),
            None => Ok((false, py.None()).into_pyobject(py)?.into_any().unbind()),
        }
    }

    // Lazy factories may close over a Python schema which points back to this
    // native node. Participate in Python GC so those cycles are collectible.
    fn __traverse__(&self, visit: PyVisit<'_>) -> std::result::Result<(), PyTraverseError> {
        for child in &self.children {
            visit.call(child)?;
        }
        for arg in &self.args {
            visit.call(arg)?;
        }
        if let Some(template) = &self.error_template {
            visit.call(&template.params)?;
        }
        Ok(())
    }

    fn __clear__(&mut self) {
        self.kind = Kind::Cleared;
        self.children.clear();
        self.args.clear();
        self.json_fast = false;
        self.has_async = false;
        self.error_template = None;
    }
}
