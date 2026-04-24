import logging
import time
from pathlib import Path
from typing import List, Tuple
from dataclasses import dataclass
from dotenv import load_dotenv
from src.managers.s3 import S3Manager, UploadResult

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger(__name__)


@dataclass
class RecoveryTask:
    """Task for recovering files from tmp to source."""
    source_key: str  # tmp/{project}/{task}/taskcase/image|label/file
    target_key: str  # source/{project}/{task}/taskcase/image|label/file
    file_type: str   # 'image' or 'label'


def collect_recovery_tasks(
    s3: S3Manager,
    project_name: str,
    task_id: str
) -> Tuple[List[RecoveryTask], List[RecoveryTask]]:
    """
    Collect recovery tasks from S3 tmp directory.
    
    Scans tmp/{project_name}/{task_id}/*/image/ and */label/ directories
    to find files that need to be recovered to source.
    
    Args:
        s3: S3Manager instance
        project_name: Project name
        task_id: Task ID
        
    Returns:
        Tuple of (image_tasks, label_tasks)
    """
    image_tasks: List[RecoveryTask] = []
    label_tasks: List[RecoveryTask] = []
    
    # List all objects in tmp directory
    tmp_prefix = f"tmp/{project_name}/{task_id}/"
    logger.info(f"Scanning tmp directory: {tmp_prefix}")
    
    all_objects = s3.list_objects(prefix=tmp_prefix)
    logger.info(f"Found {len(all_objects)} objects in tmp directory")
    
    # Process each object
    for obj_key in all_objects:
        # Parse the key structure: tmp/{project}/{task_id}/{taskcase}/image|label/{filename}
        parts = obj_key.split('/')
        if len(parts) < 6:
            continue
        
        # Extract components
        prefix, project, task, taskcase, file_type, *filename_parts = parts
        
        if prefix != "tmp" or project != project_name or task != task_id:
            continue
        
        if file_type not in ("image", "label"):
            continue
        
        filename = "/".join(filename_parts)  # Handle nested paths
        if not filename:
            continue
        
        # Create target key in source directory
        target_key = f"source/{project_name}/{task_id}/{taskcase}/{file_type}/{filename}"
        
        # Create recovery task
        recovery_task = RecoveryTask(
            source_key=obj_key,
            target_key=target_key,
            file_type=file_type
        )
        
        if file_type == "image":
            image_tasks.append(recovery_task)
        else:
            label_tasks.append(recovery_task)
    
    return image_tasks, label_tasks


def copy_and_delete_object(
    s3: S3Manager,
    source_key: str,
    target_key: str,
    skip_existing: bool = True
) -> Tuple[bool, str]:
    """
    Copy object from source to target and delete source.
    
    Args:
        s3: S3Manager instance
        source_key: Source S3 key
        target_key: Target S3 key
        skip_existing: Skip if target already exists
        
    Returns:
        Tuple of (success, status_message)
    """
    try:
        # Check if target already exists
        if skip_existing and s3.check_file_exists(target_key):
            return True, "already_exists"
        
        # Copy object
        s3.client.copy_object(
            Bucket=s3.bucket_name,
            CopySource={"Bucket": s3.bucket_name, "Key": source_key},
            Key=target_key
        )
        
        # Delete source after successful copy
        s3.delete_object(source_key)
        
        return True, "recovered"
    except Exception as e:
        return False, str(e)


def recover_tasks_parallel(
    s3: S3Manager,
    tasks: List[RecoveryTask],
    task_type: str,
    max_workers: int = 10,
    skip_existing: bool = True
) -> UploadResult:
    """
    Recover multiple files in parallel using thread pool.
    
    Args:
        s3: S3Manager instance
        tasks: List of RecoveryTask to execute
        task_type: Description of task type for logging
        max_workers: Number of parallel workers
        skip_existing: Skip files that already exist in target location
        
    Returns:
        UploadResult with statistics
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    
    start_time = time.time()
    result = UploadResult(total=len(tasks))
    
    if not tasks:
        logger.info(f"No {task_type} to recover")
        return result
    
    logger.info(f"Starting to recover {len(tasks)} {task_type} with {max_workers} workers")
    
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_task = {
            executor.submit(
                copy_and_delete_object, s3, task.source_key, task.target_key, skip_existing
            ): task
            for task in tasks
        }
        
        completed = 0
        for future in as_completed(future_to_task):
            task = future_to_task[future]
            completed += 1
            
            try:
                success, status = future.result()
                
                if success:
                    if status == "already_exists":
                        result.skipped += 1
                        if completed % 100 == 0:
                            logger.debug(
                                f"Progress: {completed}/{len(tasks)} - "
                                f"Skipped: {task.source_key.split('/')[-1]}"
                            )
                    else:
                        result.success += 1
                        if completed % 100 == 0:
                            logger.info(
                                f"Progress: {completed}/{len(tasks)} - "
                                f"Recovered: {task.source_key.split('/')[-1]}"
                            )
                else:
                    result.failed += 1
                    result.failed_files.append((task.source_key, status))
                    logger.error(f"Recovery failed: {task.source_key.split('/')[-1]} - {status}")
            
            except Exception as e:
                result.failed += 1
                result.failed_files.append((task.source_key, str(e)))
                logger.error(f"Task execution error: {task.source_key.split('/')[-1]} - {e}")
    
    elapsed = time.time() - start_time
    
    logger.info(f"Completed recovery of {task_type}:")
    logger.info(f"- Total: {result.total}")
    logger.info(f"- Success: {result.success}")
    logger.info(f"- Skipped: {result.skipped}")
    logger.info(f"- Failed: {result.failed}")
    logger.info(f"- Time: {elapsed:.2f}s")
    
    if result.failed > 0:
        logger.warning("Failed files (first 5):")
        for path, error in result.failed_files[:5]:
            logger.warning(f"  - {path}: {error}")
        
        if len(result.failed_files) > 5:
            logger.warning(f"  ... {len(result.failed_files) - 5} more failed")
    
    return result


def manual_recovery_from_tmp(
    project_name: str,
    task_id: str,
    max_workers: int = 10,
    skip_existing: bool = True
) -> None:
    """
    Manually recover files from tmp to source directory.
    
    Args:
        project_name: Project name
        task_id: Task ID
        max_workers: Number of parallel workers
        skip_existing: Skip files that already exist in target location
    """
    # Initialize S3 Manager
    s3 = S3Manager()
    
    logger.info("S3 Manager initialized")
    logger.info(f"  Endpoint: {s3.endpoint_url}")
    logger.info(f"  Bucket: {s3.bucket_name}")
    logger.info("")
    
    # Start recovery
    total_start = time.time()
    logger.info("=" * 60)
    logger.info("Starting recovery from tmp to source")
    logger.info("=" * 60)
    logger.info(f"Project name: {project_name}")
    logger.info(f"Task ID: {task_id}")
    logger.info(f"Source prefix: tmp/{project_name}/{task_id}")
    logger.info(f"Target prefix: source/{project_name}/{task_id}")
    logger.info(f"Max workers: {max_workers}")
    logger.info(f"Skip existing: {skip_existing}")
    logger.info("=" * 60)
    
    # Collect recovery tasks
    logger.info("Scanning files in tmp directory...")
    image_tasks, label_tasks = collect_recovery_tasks(s3, project_name, task_id)
    
    total_tasks = len(image_tasks) + len(label_tasks)
    logger.info(f"Found {total_tasks} files to recover:")
    logger.info(f"  Images: {len(image_tasks)}")
    logger.info(f"  Labels: {len(label_tasks)}")
    logger.info("=" * 60)
    
    if total_tasks == 0:
        logger.warning("No files found to recover. Exiting.")
        return
    
    # Recover images & labels
    logger.info("Step 1/2: Recover images")
    image_result = recover_tasks_parallel(
        s3, image_tasks, "images", max_workers=max_workers, skip_existing=skip_existing
    )
    
    logger.info("Step 2/2: Recover labels")
    label_result = recover_tasks_parallel(
        s3, label_tasks, "labels", max_workers=max_workers, skip_existing=skip_existing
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
    
    total_recovered = image_result.success + label_result.success
    if total_recovered > 0:
        logger.info(f"Average speed: {total_recovered/total_elapsed:.2f} files/second")
    
    logger.info("=" * 60)
    
    # Check if all recoveries succeeded
    all_success = (image_result.failed + label_result.failed) == 0
    if all_success:
        logger.info("All files recovered successfully!")
        
        # Upload recovery completion marker
        marker_key = f"source/{project_name}/{task_id}/_recovery_complete.marker"
        logger.info(f"Uploading recovery completion marker: {marker_key}")
        
        marker_data = f"Recovery completed at {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        marker_uploaded = s3.upload_object(
            marker_key, marker_data.encode("utf-8"), skip_existing=False
        )
        
        if marker_uploaded:
            logger.info("✓ Recovery completion marker created successfully")
        else:
            logger.warning("✗ Failed to create recovery completion marker")
    else:
        logger.warning("Some files failed to recover, please check the logs")
        logger.warning("Recovery completion marker NOT created due to failures")


def main() -> None:
    """Main entry point for manual recovery script."""
    load_dotenv()
    
    # Configure these variables as needed
    project_name = "PII"
    task_id = "ui"  # Replace with actual task ID
    
    manual_recovery_from_tmp(
        project_name=project_name,
        task_id=task_id,
        max_workers=10,
        skip_existing=True
    )


if __name__ == "__main__":
    main()
