import logging
import sys
from typing import Any, Dict

from dotenv import load_dotenv

from option import get_opts
from src.managers.cvat import CVATManager
from src.managers.s3 import S3Manager
from src.utils.logger import setup_logger_with_s3
from src.workflows.export_workflows import auto_export_workflow
from src.workflows.import_workflows import auto_import_workflow


def run_import_workflow(
    args: Any,
    logger: logging.Logger,
    s3_manager: S3Manager,
    cvat_manager: CVATManager
) -> Dict[str, Any]:

    logger.info("Starting Import Workflow...")
    result = auto_import_workflow(
        s3_manager=s3_manager,
        cvat_manager=cvat_manager,
        cloud_storage_name=args.cloud_storage,
        dry_run=args.dry_run,
        max_upload=args.max_upload,
        max_import=args.max_import,
        base_dir=args.base_dir,
        yaml_path=args.yaml_path,
    )
  
    return result


def run_export_workflow(
    args: Any,
    logger: logging.Logger,
    s3_manager: S3Manager,
    cvat_manager: CVATManager
) -> Dict[str, Any]:

    logger.info("Starting Export Workflow...")
    result = auto_export_workflow(
        s3_manager=s3_manager,
        cvat_manager=cvat_manager,
        dry_run=args.dry_run,
        target_stage=args.target_stage,
        target_state=args.target_state,
        yaml_path=args.yaml_path
    )
    
    return result


def main() -> None:
    load_dotenv()
    args = get_opts()
    
    
    # Setup logger - configures ROOT logger to capture all module logs
    logger, s3_handler, log_filename = setup_logger_with_s3(
        log_prefix = "cronjob",
        level = logging.INFO
    )
    
    # Check and create base_dir if it doesn't exist
    if not args.base_dir.exists():
        logger.info(f"Base directory {args.base_dir} does not exist, creating it...")
        args.base_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"✓ Created base directory: {args.base_dir}")
        logger.info("")
        
    else:
        logger.info(f"✓ Base directory exists: {args.base_dir}")
        logger.info("")
    
    # Initialize shared managers
    s3_manager: S3Manager | None = None
    cvat_manager: CVATManager | None = None
    
    try:
        logger.info(f"Log filename: {log_filename}")
        logger.info("")
        
        # Initialize managers
        logger.info("Initializing shared managers...")
        s3_manager = S3Manager()
        logger.info(
            f"✓ S3Manager initialized - Endpoint: {s3_manager.endpoint_url}, "
            f"Bucket: {s3_manager.bucket_name}"
        )
        
        cvat_manager = CVATManager()
        logger.info(
            f"✓ CVATManager initialized - Host: {cvat_manager.host}, "
            f"Username: {cvat_manager.username}"
        )
        logger.info("")
        
        # Execute workflows
        result1 = run_import_workflow(args, logger, s3_manager, cvat_manager)
        result2 = run_export_workflow(args, logger, s3_manager, cvat_manager)
        
        # Upload logs to S3
        logger.info("")
        logger.info("Uploading logs to S3...")
        s3_handler.upload_to_s3(s3_manager, log_filename)
        
        # Exit with appropriate status
        failed_count = result1.get("failed", 0) + result2.get("failed", 0)
        sys.exit(0 if failed_count == 0 else 1)
    
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        
        # Try to upload logs even if there was an error
        if s3_manager:
            try:
                logger.info("")
                logger.info("Attempting to upload error logs to S3...")
                s3_handler.upload_to_s3(s3_manager, log_filename)
                
            except Exception as upload_error:
                logger.error(f"Failed to upload logs: {upload_error}")
        
        sys.exit(1)


if __name__ == "__main__":
    main()
