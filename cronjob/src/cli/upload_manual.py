import logging
import time
from pathlib import Path
from dotenv import load_dotenv
from src.managers.s3 import S3Manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger(__name__)


def manual_upload_to_s3(
    base_path: Path = Path("../../data/ui"),
    project_name: str = "PII",
    task_name: str = "ui",
    max_workers: int = 10,
    skip_existing: bool = True
) -> None:
 
    # Initialize S3 Manager
    s3 = S3Manager()
    
    logger.info("S3 Manager initialized")
    logger.info(f"  Endpoint: {s3.endpoint_url}")
    logger.info(f"  Bucket: {s3.bucket_name}")
    logger.info("")
    
    # Start upload
    total_start = time.time()
    logger.info("=" * 60)
    logger.info("Starting to upload to S3")
    logger.info("=" * 60)
    logger.info(f"Local path: {base_path}")
    logger.info(f"Project name: {project_name}")
    logger.info(f"Task name: {task_name}")
    logger.info(f"S3 prefix: source/{project_name}/{task_name}")
    logger.info(f"Max workers: {max_workers}")
    logger.info(f"Skip existing: {skip_existing}")
    logger.info("=" * 60)
    
    # Collect tasks
    logger.info("Scanning files...")
    image_tasks, label_tasks = s3.collect_upload_tasks(base_path, project_name, task_name)
    
    total_tasks = len(image_tasks) + len(label_tasks)
    logger.info(f"Found {total_tasks} files to process:")
    logger.info(f"  Images: {len(image_tasks)}")
    logger.info(f"  Labels: {len(label_tasks)}")
    logger.info("=" * 60)
    
    # Upload images & labels
    logger.info("Step 1/2: Upload images")
    image_result = s3.upload_tasks_parallel(
        image_tasks, "images", max_workers=max_workers, skip_existing=skip_existing
    )
    
    logger.info("Step 2/2: Upload labels")
    label_result = s3.upload_tasks_parallel(
        label_tasks, "labels", max_workers=max_workers, skip_existing=skip_existing
    )
    
    # Summary
    total_elapsed = time.time() - total_start
    logger.info("=" * 60)
    logger.info("Final summary")
    logger.info("=" * 60)
    logger.info(
        f"Images: Success {image_result.success}, "
        f"Skipped {image_result.skipped}, Failed {image_result.failed}"
    )
    logger.info(
        f"Labels: Success {label_result.success}, "
        f"Skipped {label_result.skipped}, Failed {label_result.failed}"
    )
    logger.info(f"Total time: {total_elapsed:.2f}s ({total_elapsed/60:.2f} minutes)")
    
    total_uploaded = image_result.success + label_result.success
    if total_uploaded > 0:
        logger.info(f"Average speed: {total_uploaded/total_elapsed:.2f} files/second")
    
    logger.info("=" * 60)
    
    # Check if all uploads succeeded
    all_success = (image_result.failed + label_result.failed) == 0
    if all_success:
        logger.info("All files uploaded successfully!")
        
        # Upload completion marker
        marker_key = f"source/{project_name}/{task_name}/_upload_complete.marker"
        logger.info(f"Uploading completion marker: {marker_key}")
        
        marker_data = f"Upload completed at {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        marker_uploaded = s3.upload_object(
            marker_key, marker_data.encode("utf-8"), skip_existing=False
        )
        
        if marker_uploaded:
            logger.info("✓ Upload completion marker created successfully")
        else:
            logger.warning("✗ Failed to create upload completion marker")
    else:
        logger.warning("Some files failed to upload, please check the logs")
        logger.warning("Upload completion marker NOT created due to failures")


def main() -> None:
    """Main entry point for manual upload script."""
    load_dotenv()
    
    # Configure these variables as needed
    project_name = "PII"
    task_name = "ui"
    base_dir = Path("data") / task_name
    
    manual_upload_to_s3(
        base_path=base_dir,
        project_name=project_name,
        task_name=task_name,
        max_workers=10,
        skip_existing=True
    )


if __name__ == "__main__":
    main()
