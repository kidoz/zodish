//! Validation paths, aggregated issues, and their Python/GC representation.

use std::sync::Arc;

use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::exceptions::PyRecursionError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

use crate::MAX_DEPTH;

pub(crate) enum PathPart {
    Value(Py<PyAny>),
    Index(usize),
}

impl PathPart {
    pub(crate) fn clone_ref(&self, py: Python<'_>) -> Self {
        match self {
            Self::Value(value) => Self::Value(value.clone_ref(py)),
            Self::Index(index) => Self::Index(*index),
        }
    }

    fn to_py(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        match self {
            Self::Value(value) => Ok(value.clone_ref(py)),
            Self::Index(index) => Ok((*index).into_pyobject(py)?.into_any().unbind()),
        }
    }

    pub(crate) fn visit(&self, visit: &PyVisit<'_>) -> std::result::Result<(), PyTraverseError> {
        if let Self::Value(value) = self {
            visit.call(value)?;
        }
        Ok(())
    }
}

pub(crate) type Path = Vec<PathPart>;
pub(crate) type Result<T> = std::result::Result<T, Error>;

pub(crate) struct Issue {
    code: Arc<str>,
    message: Arc<str>,
    pub(crate) path: Path,
    pub(crate) branches: Vec<Vec<Issue>>,
    params: Py<PyAny>,
}

pub(crate) struct ErrorTemplate {
    pub(crate) code: Arc<str>,
    pub(crate) message: Arc<str>,
    pub(crate) params: Py<PyAny>,
}

pub(crate) enum Error {
    Invalid(Vec<Issue>),
    Python(PyErr),
}

impl Error {
    pub(crate) fn is_control(&self, py: Python<'_>) -> bool {
        matches!(self, Self::Python(error) if !error.is_instance_of::<pyo3::exceptions::PyException>(py))
    }

    // Locate relative model and compound codec errors, including union branches.
    pub(crate) fn with_path_prefix(mut self, py: Python<'_>, path: &Path) -> Self {
        if let Self::Invalid(issues) = &mut self {
            let mut pending: Vec<_> = issues.iter_mut().collect();
            while let Some(issue) = pending.pop() {
                let mut absolute: Path = path.iter().map(|part| part.clone_ref(py)).collect();
                absolute.append(&mut issue.path);
                issue.path = absolute;
                pending.extend(issue.branches.iter_mut().flatten());
            }
        }
        self
    }
}

impl From<PyErr> for Error {
    fn from(error: PyErr) -> Self {
        Self::Python(error)
    }
}

impl From<std::convert::Infallible> for Error {
    fn from(never: std::convert::Infallible) -> Self {
        match never {}
    }
}

impl Issue {
    pub(crate) fn new(
        py: Python<'_>,
        code: &str,
        message: &str,
        path: &Path,
        params: Bound<'_, PyAny>,
    ) -> Self {
        Self {
            code: Arc::from(code),
            message: Arc::from(message),
            path: path.iter().map(|part| part.clone_ref(py)).collect(),
            branches: Vec::new(),
            params: params.unbind(),
        }
    }

    pub(crate) fn from_template(py: Python<'_>, template: &ErrorTemplate, path: &Path) -> Self {
        Self {
            code: template.code.clone(),
            message: template.message.clone(),
            path: path.iter().map(|part| part.clone_ref(py)).collect(),
            branches: Vec::new(),
            params: template.params.clone_ref(py),
        }
    }

    pub(crate) fn simple(py: Python<'_>, code: &str, message: &str, path: &Path) -> Self {
        Self::new(py, code, message, path, PyDict::new(py).into_any())
    }

    pub(crate) fn duplicate_key(
        py: Python<'_>,
        path: &Path,
        keys: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let params = PyDict::new(py);
        params.set_item("keys", keys)?;
        Ok(Self::new(
            py,
            "duplicate_key",
            "Multiple input aliases supplied",
            path,
            params.into_any(),
        ))
    }

    /// Track source keys independently of value success so collisions still
    /// aggregate when either value is invalid.
    pub(crate) fn check_record_key(
        seen: &Bound<'_, PyDict>,
        source: &Bound<'_, PyAny>,
        parsed: &Bound<'_, PyAny>,
        path: &Path,
        issues: &mut Vec<Issue>,
    ) -> PyResult<()> {
        if let Some(first) = seen.get_item(parsed)? {
            let py = seen.py();
            let params = PyDict::new(py);
            params.set_item("keys", (first, source))?;
            issues.push(Issue::new(
                py,
                "duplicate_key",
                "Multiple input keys map to the same key",
                path,
                params.into_any(),
            ));
        } else {
            seen.set_item(parsed, source)?;
        }
        Ok(())
    }

    fn to_raw(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        struct Frame<'a> {
            issue: &'a Issue,
            done_branches: Vec<Py<PyAny>>,
            partial: Vec<Py<PyAny>>,
            branch_idx: usize,
            child_idx: usize,
        }

        fn build_raw(
            py: Python<'_>,
            issue: &Issue,
            branch_tuples: Vec<Py<PyAny>>,
        ) -> PyResult<Py<PyAny>> {
            let path = PyTuple::new(
                py,
                issue
                    .path
                    .iter()
                    .map(|part| part.to_py(py))
                    .collect::<PyResult<Vec<_>>>()?,
            )?;
            let branches = PyTuple::new(py, branch_tuples)?;
            Ok((
                issue.code.as_ref(),
                issue.message.as_ref(),
                path,
                branches,
                issue.params.bind(py),
            )
                .into_pyobject(py)?
                .into_any()
                .unbind())
        }

        if self.branches.is_empty() {
            return build_raw(py, self, Vec::new());
        }
        // Owned by-value issue trees cannot contain pointer cycles, so an
        // explicit heap stack serializes any depth without native recursion.
        let mut stack = vec![Frame {
            issue: self,
            done_branches: Vec::new(),
            partial: Vec::new(),
            branch_idx: 0,
            child_idx: 0,
        }];
        let mut completed: Option<Py<PyAny>> = None;
        loop {
            if let Some(raw) = completed.take() {
                match stack.last_mut() {
                    Some(parent) => {
                        parent.partial.push(raw);
                        parent.child_idx += 1;
                    }
                    None => return Ok(raw),
                }
            }
            let top = stack.last_mut().expect("stack is non-empty");
            while top.branch_idx < top.issue.branches.len()
                && top.child_idx >= top.issue.branches[top.branch_idx].len()
            {
                let branch_items = std::mem::take(&mut top.partial);
                top.done_branches
                    .push(PyTuple::new(py, branch_items)?.into_any().unbind());
                top.branch_idx += 1;
                top.child_idx = 0;
            }
            if top.branch_idx == top.issue.branches.len() {
                let finished = stack.pop().expect("stack is non-empty");
                completed = Some(build_raw(py, finished.issue, finished.done_branches)?);
            } else {
                let child = &top.issue.branches[top.branch_idx][top.child_idx];
                stack.push(Frame {
                    issue: child,
                    done_branches: Vec::new(),
                    partial: Vec::new(),
                    branch_idx: 0,
                    child_idx: 0,
                });
            }
        }
    }

    pub(crate) fn from_python(value: &Bound<'_, PyAny>) -> PyResult<Self> {
        struct Frame {
            code: Arc<str>,
            message: Arc<str>,
            path: Path,
            params: Py<PyAny>,
            branches_items: Vec<Vec<Py<PyAny>>>,
            done_branches: Vec<Vec<Issue>>,
            partial_branch: Vec<Issue>,
            branch_idx: usize,
            child_idx: usize,
            depth: usize,
        }

        fn read_frame(value: &Bound<'_, PyAny>, depth: usize) -> PyResult<Frame> {
            if depth >= MAX_DEPTH {
                return Err(issue_depth_error());
            }
            let py = value.py();
            let mut path = Vec::new();
            for part in value.getattr("path")?.try_iter()? {
                path.push(PathPart::Value(part?.unbind()));
            }
            let mut branches_items = Vec::new();
            for branch in value.getattr("branches")?.try_iter()? {
                let branch = branch?;
                let mut items = Vec::new();
                for item in branch.try_iter()? {
                    items.push(item?.unbind());
                }
                branches_items.push(items);
            }
            let params = match value.getattr("params") {
                Ok(params) => params.unbind(),
                Err(error) if error.is_instance_of::<pyo3::exceptions::PyAttributeError>(py) => {
                    PyDict::new(py).into_any().unbind()
                }
                Err(error) => return Err(error),
            };
            Ok(Frame {
                code: Arc::from(value.getattr("code")?.extract::<String>()?),
                message: Arc::from(value.getattr("message")?.extract::<String>()?),
                path,
                params,
                branches_items,
                done_branches: Vec::new(),
                partial_branch: Vec::new(),
                branch_idx: 0,
                child_idx: 0,
                depth,
            })
        }

        // Iterative post-order conversion checks stack safety per level while
        // keeping MAX_DEPTH as the cycle/branch-depth guard.
        let py = value.py();
        let root = read_frame(value, 0)?;
        let mut stack = vec![root];
        let mut completed: Option<Issue> = None;
        loop {
            if let Some(issue) = completed.take() {
                match stack.last_mut() {
                    Some(parent) => {
                        parent.partial_branch.push(issue);
                        parent.child_idx += 1;
                    }
                    None => return Ok(issue),
                }
            }
            let top = stack.last_mut().expect("stack is non-empty");
            while top.branch_idx < top.branches_items.len()
                && top.child_idx >= top.branches_items[top.branch_idx].len()
            {
                top.done_branches
                    .push(std::mem::take(&mut top.partial_branch));
                top.branch_idx += 1;
                top.child_idx = 0;
            }
            if top.branch_idx == top.branches_items.len() {
                let finished = stack.pop().expect("stack is non-empty");
                completed = Some(Issue {
                    code: finished.code,
                    message: finished.message,
                    path: finished.path,
                    branches: finished.done_branches,
                    params: finished.params,
                });
            } else {
                let next_depth = top.depth + 1;
                if next_depth >= MAX_DEPTH {
                    return Err(issue_depth_error());
                }
                let child = top.branches_items[top.branch_idx][top.child_idx].bind(py);
                let child_frame = read_frame(child, next_depth)?;
                stack.push(child_frame);
            }
        }
    }
}

#[pyclass(module = "zodish._native")]
pub(crate) struct NativeIssueBundle {
    pub(crate) issues: Vec<Issue>,
}

#[pymethods]
impl NativeIssueBundle {
    fn to_raw(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        let issues = self
            .issues
            .iter()
            .map(|issue| issue.to_raw(py))
            .collect::<PyResult<Vec<_>>>()?;
        Ok(PyTuple::new(py, issues)?.into_any().unbind())
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> std::result::Result<(), PyTraverseError> {
        for issue in &self.issues {
            visit_issue(issue, &visit)?;
        }
        Ok(())
    }

    fn __clear__(&mut self) {
        self.issues.clear();
    }
}

fn issue_depth_error() -> PyErr {
    PyRecursionError::new_err("Issue branch depth exceeds 256 levels")
}

pub(crate) fn visit_issue(
    issue: &Issue,
    visit: &PyVisit<'_>,
) -> std::result::Result<(), PyTraverseError> {
    // Most issues have no branches; keep the common GC path allocation-free.
    if issue.branches.is_empty() {
        for part in &issue.path {
            part.visit(visit)?;
        }
        visit.call(&issue.params)?;
        return Ok(());
    }
    // Owned by-value trees cannot contain reference cycles; traverse every
    // branch and params mapping iteratively without truncating GC visits.
    let mut pending = vec![issue];
    while let Some(current) = pending.pop() {
        for part in &current.path {
            part.visit(visit)?;
        }
        visit.call(&current.params)?;
        for branch in &current.branches {
            for child in branch {
                pending.push(child);
            }
        }
    }
    Ok(())
}
