import logging
import sys
from datetime import datetime
from io import StringIO
from typing import TYPE_CHECKING, Tuple

if TYPE_CHECKING:
    from ..managers.s3 import S3Manager


class S3LogHandler(logging.Handler):
    """
    Custom logging handler that buffers logs in memory and uploads to S3.
    
    Captures all log records to a StringIO buffer that can later be uploaded
    to S3 for persistent storage and analysis.
    """
    
    def __init__(self, level: int = logging.INFO) -> None:
        """
        Initialize the S3 log handler.
        
        Args:
            level: Logging level threshold (default: INFO)
        """
        super().__init__(level)
        self.log_buffer = StringIO()
    
    def emit(self, record: logging.LogRecord) -> None:
        """
        Emit a log record to the buffer.
        
        Args:
            record: The log record to emit
        """
        try:
            msg = self.format(record)
            self.log_buffer.write(f"{msg}\n")
        except Exception:
            self.handleError(record)
    
    def get_logs(self) -> str:
        """
        Get the complete log content from buffer.
        
        Returns:
            Complete log content as string
        """
        return self.log_buffer.getvalue()
    
    def upload_to_s3(self, s3_manager: "S3Manager", log_filename: str) -> bool:
        """
        Upload buffered logs to S3 storage.
        
        Args:
            s3_manager: S3Manager instance for uploading
            log_filename: Name of the log file in S3
            
        Returns:
            True if upload succeeded, False otherwise
        """
        try:
            log_content = self.get_logs()
            if not log_content:
                return False
            
            s3_key = f"logs/{log_filename}"
            success = s3_manager.upload_object(
                s3_key=s3_key,
                data=log_content.encode("utf-8"),
                skip_existing=False  # Always overwrite
            )
            
            status_symbol = "✓" if success else "✗"
            status_msg = "uploaded to" if success else "failed to upload to"
            print(f"\n{status_symbol} Log {status_msg} S3: {s3_key}")
            
            return success
        except Exception as e:
            print(f"\n✗ Error uploading log to S3: {e}")
            return False
    
    def close(self) -> None:
        """Clean up resources when closing the handler."""
        self.log_buffer.close()
        super().close()


def setup_logger_with_s3(
    log_prefix: str = "cronjob",
    level: int = logging.INFO
) -> Tuple[logging.Logger, S3LogHandler, str]:
    """
    Set up a logger that outputs to both console and S3 buffer.
    
    Configures the root logger with two handlers:
    1. Console handler for real-time output
    2. S3 handler that buffers logs for later upload
    
    Args:
        log_prefix: Prefix for the log filename (default: "cronjob")
        level: Logging level threshold (default: INFO)
        
    Returns:
        Tuple of (logger, s3_handler, log_filename)
        - logger: Configured root logger instance
        - s3_handler: S3LogHandler for later upload
        - log_filename: Generated log filename with timestamp
        
    Example:
        >>> logger, s3_handler, filename = setup_logger_with_s3("import")
        >>> logger.info("Starting import workflow")
        >>> s3_handler.upload_to_s3(s3_manager, filename)
    """
    # Generate timestamped log filename
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log_filename = f"{log_prefix}_{timestamp}.log"
    
    # Configure root logger (all module loggers inherit from this)
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers.clear()  # Remove existing handlers
    
    # Create formatter for consistent log format
    formatter = logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    
    # Console handler - real-time output to stdout
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)
    
    # S3 handler - buffer logs for upload
    s3_handler = S3LogHandler(level)
    s3_handler.setFormatter(formatter)
    root_logger.addHandler(s3_handler)
    
    return root_logger, s3_handler, log_filename
