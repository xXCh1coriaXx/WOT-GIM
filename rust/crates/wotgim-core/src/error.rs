//! Standardized error codes and structured API/worker error type.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    ValidationError,
    ConfigConflict,
    ConfigVersionUnsupported,
    ClientInvalid,
    ClientVersionMismatch,
    GameRunning,
    Busy,
    Cancelled,
    NotFound,
    IoError,
    PackageError,
    WorkerError,
    InternalError,
}

impl ErrorCode {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::ValidationError => "validation_error",
            Self::ConfigConflict => "config_conflict",
            Self::ConfigVersionUnsupported => "config_version_unsupported",
            Self::ClientInvalid => "client_invalid",
            Self::ClientVersionMismatch => "client_version_mismatch",
            Self::GameRunning => "game_running",
            Self::Busy => "busy",
            Self::Cancelled => "cancelled",
            Self::NotFound => "not_found",
            Self::IoError => "io_error",
            Self::PackageError => "package_error",
            Self::WorkerError => "worker_error",
            Self::InternalError => "internal_error",
        }
    }

    pub fn from_wire(raw: &str) -> Self {
        match raw {
            "validation_error" => Self::ValidationError,
            "config_conflict" => Self::ConfigConflict,
            "config_version_unsupported" => Self::ConfigVersionUnsupported,
            "client_invalid" => Self::ClientInvalid,
            "client_version_mismatch" => Self::ClientVersionMismatch,
            "game_running" => Self::GameRunning,
            "busy" => Self::Busy,
            "cancelled" => Self::Cancelled,
            "not_found" => Self::NotFound,
            "io_error" => Self::IoError,
            "package_error" => Self::PackageError,
            "worker_error" => Self::WorkerError,
            _ => Self::InternalError,
        }
    }

    pub fn http_status(self) -> u16 {
        match self {
            Self::ValidationError | Self::ClientInvalid => 400,
            Self::NotFound => 404,
            Self::ConfigConflict | Self::ClientVersionMismatch | Self::GameRunning | Self::Busy | Self::PackageError => 409,
            Self::ConfigVersionUnsupported => 422,
            Self::Cancelled => 499,
            Self::IoError | Self::WorkerError | Self::InternalError => 500,
        }
    }
}

#[derive(Debug, Clone)]
pub struct AppError {
    pub code: ErrorCode,
    pub message: String,
    pub details: Option<Value>,
}

pub type AppResult<T> = Result<T, AppError>;

impl AppError {
    pub fn new(code: ErrorCode, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            details: None,
        }
    }

    pub fn with_details(mut self, details: Value) -> Self {
        self.details = Some(details);
        self
    }

    pub fn validation(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::ValidationError, message)
    }

    pub fn not_found(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::NotFound, message)
    }

    pub fn busy(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::Busy, message)
    }

    pub fn io(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::IoError, message)
    }

    pub fn worker(message: impl Into<String>) -> Self {
        Self::new(ErrorCode::WorkerError, message)
    }

    pub fn http_status(&self) -> u16 {
        self.code.http_status()
    }

    pub fn to_json(&self) -> Value {
        let mut obj = json!({
            "error": self.message,
            "code": self.code.as_str(),
        });
        if let Some(ref d) = self.details {
            if let Some(map) = obj.as_object_mut() {
                map.insert("details".into(), d.clone());
            }
        }
        obj
    }
}

impl fmt::Display for AppError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for AppError {}

impl From<std::io::Error> for AppError {
    fn from(err: std::io::Error) -> Self {
        let code = if err.kind() == std::io::ErrorKind::NotFound {
            ErrorCode::NotFound
        } else {
            ErrorCode::IoError
        };
        Self::new(code, err.to_string())
    }
}

impl From<serde_json::Error> for AppError {
    fn from(err: serde_json::Error) -> Self {
        Self::new(ErrorCode::ValidationError, format!("Invalid JSON: {err}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn error_serializes_with_code_and_details() {
        let err = AppError::new(ErrorCode::ConfigVersionUnsupported, "Too new")
            .with_details(json!({"found": 99, "supported": 1}));
        assert_eq!(err.http_status(), 422);
        let j = err.to_json();
        assert_eq!(j["error"], "Too new");
        assert_eq!(j["code"], "config_version_unsupported");
        assert_eq!(j["details"]["found"], 99);
    }
}
