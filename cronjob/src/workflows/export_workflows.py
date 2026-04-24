import logging
from pathlib import Path
from typing import Any, Dict

from ..managers.cvat import CVATManager
from ..managers.s3 import S3Manager
from ..services.export import ExportService
from ..services.file_generator import SupportFileGenerator

logger = logging.getLogger(__name__)


def auto_export_workflow(
    s3_manager: S3Manager,
    cvat_manager: CVATManager,
    dry_run: bool = False,
    target_stage: str = "acceptance",
    target_state: str = "completed",
    yaml_path: Path = Path("setting/ui_labelmap.yaml")
) -> Dict[str, Any]:
    """
    Automated export workflow from CVAT to S3.
    
    Scans CVAT for completed tasks, exports annotations, updates S3,
    validates results, and performs cleanup.
    
    Workflow:
    1. Scan CVAT for tasks with jobs at target stage/state
    2. For each triggered task, get ALL jobs (not just trigger jobs)
    3. Export all annotations and update S3 label files
    4. Validate file counts
    5. Move source to tmp and delete CVAT task
    
    Args:
        s3_manager: S3Manager instance
        cvat_manager: CVATManager instance
        dry_run: If True, only show what would be done
        target_stage: Stage filter for trigger jobs (e.g., "acceptance")
        target_state: State filter for trigger jobs (e.g., "completed")
        yaml_path: Path to label mapping YAML file
        
    Returns:
        Dict with workflow statistics:
        - scanned_tasks: Total tasks scanned in CVAT
        - triggered_tasks: Tasks meeting trigger condition
        - total_jobs: Total jobs processed
        - exported: Number of successful exports
        - failed: Number of failed exports
        - failed_jobs: List of failed job details
    """
    """
    Automated export workflow:
    1. Scan CVAT for tasks with jobs at stage=acceptance, state=completed (trigger jobs)
    2. For each triggered task, get ALL jobs regardless of stage/state
    3. Export all annotations from those jobs
    4. Update S3 label files with the changes
    
    Logic:
    - If a task has ANY job with stage=acceptance & state=completed, it's ready for export
    - Process ALL jobs in that task (not just the acceptance ones)
    - No time filtering - process all triggered tasks
    """
    
    logger.info("=" * 80)
    logger.info("Starting Automated Export Workflow")
    logger.info("=" * 80)
    logger.info(f"Trigger condition: stage={target_stage}, state={target_state}")
    logger.info(f"Will process ALL jobs in tasks that meet trigger condition")
    logger.info("")
    
    # Step 1: Get all CVAT tasks with details
    logger.info("Step 1: Fetching existing CVAT tasks...")
    all_tasks = cvat_manager.get_all_tasks_with_details()
    logger.info(f"Found {len(all_tasks)} tasks in CVAT")
    logger.info("")
    
    # Step 2: For each task, check if it has trigger jobs (acceptance+completed)
    logger.info("Step 2: Scanning for tasks ready to export...")
    logger.info(f"Looking for tasks with ANY job at stage={target_stage}, state={target_state}")
    export_service = ExportService(s3_manager)
    
    tasks_to_export = []
    
    for task_info in all_tasks:
        task_id = task_info["task_id"]
        task_name = task_info["task_name"]
        project_name = task_info["project_name"]
        
        # Check if this task has ANY trigger job (acceptance+completed)
        trigger_jobs = cvat_manager.get_jobs_for_task(
            task_id=task_id,
            stage=target_stage,
            state=target_state
        )
        
        if not trigger_jobs:
            continue
        
        # This task is triggered - get ALL jobs in this task
        all_jobs = cvat_manager.get_jobs_for_task(task_id=task_id)
        
        logger.info(f"Task {project_name}/{task_name}: TRIGGERED ({len(trigger_jobs)} acceptance job(s))")
        logger.info(f"  Will process ALL {len(all_jobs)} jobs in this task")
        
        # Add all jobs from this task
        for job in all_jobs:
            job_id = job.id
            assignee = getattr(job.assignee, 'username', 'unassigned') if job.assignee else 'unassigned'
            logger.info(f"    - Job {job_id} (stage: {job.stage}, state: {job.state}, assignee: {assignee})")
        
        tasks_to_export.append({
            "task_id": task_id,
            "task_name": task_name,
            "project_name": project_name,
            "all_jobs": all_jobs
        })
    
    logger.info("")
    
    total_jobs = sum(len(t["all_jobs"]) for t in tasks_to_export)
    logger.info(f"Found {len(tasks_to_export)} triggered tasks with {total_jobs} total jobs to export")
    logger.info("")
    
    if dry_run:
        logger.info("DRY RUN mode - No actual operations will be performed")
        return {
            "scanned_tasks": len(all_tasks),
            "triggered_tasks": len(tasks_to_export),
            "total_jobs": total_jobs,
            "exported": 0,
            "failed": 0,
            "dry_run": True
        }
    
    # Statistics
    exported = 0
    failed = 0
    failed_jobs = []
    
    # Step 3: Process all jobs from triggered tasks
    if tasks_to_export:
        logger.info("=" * 80)
        logger.info("PHASE 1: COPY AND UPDATE TO DONE")
        logger.info("=" * 80)
        
        # Track results by task
        task_results = {}
        
        job_counter = 0
        for task_idx, task_export in enumerate(tasks_to_export, 1):
            task_id = task_export["task_id"]
            task_name = task_export["task_name"]
            project_name = task_export["project_name"]
            all_jobs = task_export["all_jobs"]
            
            task_key = f"{project_name}/{task_name}"
            task_results[task_key] = {
                "task_id": task_id,
                "project_name": project_name,
                "task_name": task_name,
                "job_results": [],
                "success": False
            }
            
            logger.info(f"[Task {task_idx}/{len(tasks_to_export)}] {project_name}/{task_name} ({len(all_jobs)} jobs)")
            
            # Get CVAT label mapping (label_id -> label_name)
            cvat_label_mapping = cvat_manager.get_task_labels(task_id)
            logger.info(f"  Retrieved {len(cvat_label_mapping)} CVAT labels: {cvat_label_mapping}")
            
            # Load UI label mapping from YAML and reverse it (class_id -> label_name to label_name -> class_id)
            file_generator = SupportFileGenerator(s3_manager)
            yaml_class_to_name = file_generator.load_label_mapping(yaml_path)
            ui_label_mapping = {v: k for k, v in yaml_class_to_name.items()}  # Reverse: label_name -> class_id
            logger.info(f"  Loaded {len(ui_label_mapping)} UI label mappings from YAML: {ui_label_mapping}")
            logger.info("")
            
            for job in all_jobs:
                job_counter += 1
                job_id = job.id
                
                logger.info(f"  [{job_counter}/{total_jobs}] Processing job {job_id} (stage: {job.stage}, state: {job.state})...")
                
                try:
                    # Get annotations
                    annotations = cvat_manager.get_job_annotations(job_id)
                    
                    if not annotations:
                        logger.warning(f"  ⚠ No annotations for job {job_id} - skipping")
                        continue
                    
                    # Check if there are any shapes to export
                    if not annotations.shapes or len(annotations.shapes) == 0:
                        logger.info(f"  ○ Job {job_id} has no shapes - skipping")
                        continue
                    
                    # Debug: print first shape info
                    if len(annotations.shapes) > 0:
                        first_shape = annotations.shapes[0]
                        logger.info(f"  Sample shape: type={first_shape.type}, label_id={first_shape.label_id}, points={first_shape.points[:8] if len(first_shape.points) > 8 else first_shape.points}")
                    
                    # Copy and update to done directory
                    job_result = export_service.copy_and_update_job_to_done(
                        job_id=job_id,
                        job_data=job,
                        cvat_annotations=annotations,
                        project_name=project_name,
                        task_name=task_name,
                        cvat_label_mapping=cvat_label_mapping,
                        ui_label_mapping=ui_label_mapping
                    )
                    
                    task_results[task_key]["job_results"].append(job_result)
                    
                    updated_count = job_result.get("updated_count", 0)
                    failed_count_job = job_result.get("failed_count", 0)
                    
                    if updated_count > 0:
                        exported += 1
                        logger.info(f"  ✓ Job {job_id}: {updated_count} files, {failed_count_job} failed")
                    else:
                        logger.error(f"  ✗ Job {job_id} failed completely")
                        failed += 1
                        failed_jobs.append((job_id, "No files updated"))
                    
                except Exception as e:
                    failed += 1
                    failed_jobs.append((job_id, f"Export failed: {e}"))
                    logger.error(f"  ✗ Failed to export job {job_id}: {e}")
            
            logger.info("")
        
        # Step 3.5: Create upload complete markers for each task
        logger.info("=" * 80)
        logger.info("CREATING UPLOAD COMPLETE MARKERS")
        logger.info("=" * 80)
        
        for task_key, task_result in task_results.items():
            project_name = task_result["project_name"]
            task_name = task_result["task_name"]
            
            # Create marker file to indicate upload is complete
            marker_key = f"done/{project_name}/{task_name}/_upload_complete.marker"
            marker_content = f"Upload completed at: {__import__('datetime').datetime.now().isoformat()}\n"
            
            try:
                if export_service.s3.upload_object(marker_key, marker_content.encode('utf-8'), skip_existing=False):
                    logger.info(f"✓ Created marker for {task_key}")
                else:
                    logger.error(f"✗ Failed to create marker for {task_key}")
            except Exception as e:
                logger.error(f"✗ Error creating marker for {task_key}: {e}")
        
        logger.info("")
        
        # Step 4: Validate and cleanup
        logger.info("=" * 80)
        logger.info("PHASE 2: VALIDATION")
        logger.info("=" * 80)
        
        for task_key, task_result in task_results.items():
            project_name = task_result["project_name"]
            task_name = task_result["task_name"]
            task_id = task_result["task_id"]
            job_results = task_result["job_results"]
            
            logger.info(f"Validating {task_key}...")
            
            # Validate file counts
            validation_passed = export_service.validate_task_export(
                project_name=project_name,
                task_name=task_name,
                job_results=job_results
            )
            
            task_result["success"] = validation_passed
            
            if not validation_passed:
                logger.error(f"✗ Validation failed for {task_key} - STOPPING cleanup for this task")
            else:
                logger.info(f"✓ Validation passed for {task_key}")
            
            logger.info("")
        
        # Step 5: Cleanup (only for validated tasks)
        logger.info("=" * 80)
        logger.info("PHASE 3: CLEANUP")
        logger.info("=" * 80)
        
        for task_key, task_result in task_results.items():
            if not task_result["success"]:
                logger.warning(f"Skipping cleanup for {task_key} (validation failed)")
                continue
            
            project_name = task_result["project_name"]
            task_name = task_result["task_name"]
            task_id = task_result["task_id"]
            
            logger.info(f"Cleaning up {task_key}...")
            
            # Move source to tmp
            move_success = export_service.move_source_to_tmp(
                project_name=project_name,
                task_name=task_name
            )
            
            if not move_success:
                logger.error(f"✗ Failed to move source to tmp for {task_key}")
                continue
            
            # Delete CVAT task
            delete_success = cvat_manager.delete_task(task_id)
            
            if delete_success:
                logger.info(f"✓ Cleanup complete for {task_key}")
            else:
                logger.error(f"✗ Failed to delete CVAT task {task_id} for {task_key}")
            
            logger.info("")
    
    # Summary
    logger.info("=" * 80)
    logger.info("Export Workflow Summary")
    logger.info("=" * 80)
    logger.info(f"Total tasks scanned: {len(all_tasks)}")
    logger.info(f"Triggered tasks: {len(tasks_to_export)}")
    logger.info(f"Total jobs processed: {total_jobs}")
    logger.info(f"Successfully exported: {exported}")
    logger.info(f"Failed: {failed}")
    
    if failed_jobs:
        logger.info("")
        logger.info("Failed jobs:")
        for job_id, error in failed_jobs:
            logger.info(f"  - Job {job_id}: {error}")
    
    logger.info("=" * 80)
    
    return {
        "scanned_tasks": len(all_tasks),
        "triggered_tasks": len(tasks_to_export),
        "total_jobs": total_jobs,
        "exported": exported,
        "failed": failed,
        "failed_jobs": failed_jobs
    }