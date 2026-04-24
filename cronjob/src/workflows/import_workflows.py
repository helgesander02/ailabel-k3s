import logging
from pathlib import Path
from typing import Any, Dict, List, Tuple

from ..managers.cvat import CVATManager
from ..managers.s3 import S3Manager
from ..services.file_generator import SupportFileGenerator

logger = logging.getLogger(__name__)


def import_task_workflow(
    s3_manager: S3Manager,
    cvat_manager: CVATManager,
    project_name: str,
    task_name: str,
    cloud_storage_name: str,
    s3_project_name: str,
    s3_task_name: str,
    image_quality: int = 70,
    max_wait: int = 2000
) -> None:
    """
    Import a single task from S3 to CVAT.
    
    Downloads required files from S3 and creates a CVAT task with annotations.
    
    Args:
        s3_manager: S3Manager instance
        cvat_manager: CVATManager instance
        project_name: CVAT project name
        task_name: CVAT task name
        cloud_storage_name: Name of cloud storage in CVAT
        s3_project_name: S3 project prefix
        s3_task_name: S3 task prefix
        image_quality: JPEG compression quality (0-100)
        max_wait: Maximum wait time for task processing (seconds)
    """
    
    # Since Cloud Storage prefix is EMPTY, use full path
    manifest_prefix = f"source/{s3_project_name}/{s3_task_name}"
    manifest_name = "manifest.jsonl"
    
    # Download XML from S3
    xml_s3_key = f"source/{s3_project_name}/{s3_task_name}/ui_annotations.xml"
    logger.info(f"Downloading XML from S3: {xml_s3_key}")
    xml_data = s3_manager.download_object(xml_s3_key)
    
    if not xml_data:
        logger.error("Failed to download XML from S3")
        return
    
    logger.info(f"Downloaded XML from S3 ({len(xml_data)} bytes)")
    logger.info("")
    
    # Create task in CVAT
    result = cvat_manager.create_task_with_cloud_storage(
        project_name=project_name,
        task_name=task_name,
        cloud_storage_name=cloud_storage_name,
        manifest_path=f"{manifest_prefix}/{manifest_name}",
        xml_data=xml_data,
        image_quality=image_quality,
        max_wait=max_wait
    )
    
    # Summary
    logger.info("")
    logger.info("Result Summary:")
    logger.info(f"  Task ID: {result.task_id}")
    logger.info(f"  Images: {result.image_count}")
    logger.info(f"  Annotations imported: {'✓' if result.annotation_imported else '✗'}")
    if result.annotation_error:
        logger.info(f"  Annotation error: {result.annotation_error}")


def upload_workflow(
    s3_manager: S3Manager,
    base_dir: Path,
    yaml_path: Path,
    project_name: str,
    task_name: str,
    cvat_task_name: str,
    max_workers: int = 4,
    upload_to_s3: bool = True,
    skip_existing: bool = True
) -> None:
    """
    Generate and upload support files for CVAT task.
    
    Creates manifest.jsonl and ui_annotations.xml from S3 data.
    
    Args:
        s3_manager: S3Manager instance
        base_dir: Base directory for temporary output files
        yaml_path: Path to label mapping YAML file
        project_name: S3 project name
        task_name: S3 task name
        cvat_task_name: Name for the CVAT task
        max_workers: Number of parallel workers for processing
        upload_to_s3: Whether to upload generated files to S3
        skip_existing: Skip if files already exist in S3
    """
    
    # Initialize file generator with S3 manager
    generator = SupportFileGenerator(s3_manager)
    
    # Load label mapping
    label_mapping = generator.load_label_mapping(yaml_path)
    
    # Process and save
    xml_path, manifest_path, xml_data, manifest_data = generator.process_and_save(
        project_name=project_name,
        task_name=task_name,
        cvat_task_name=cvat_task_name,
        label_mapping=label_mapping,
        output_dir=base_dir,
        max_workers=max_workers,
        upload_to_s3=upload_to_s3,
        skip_existing=skip_existing
    )
    
    logger.info("")
    logger.info("Generated files:")
    logger.info(f"  XML: {xml_path}")
    logger.info(f"  Manifest: {manifest_path}")
    logger.info("")
    logger.info("Next steps:")
    logger.info(f"Use import workflow to import these files into CVAT")
    logger.info(f"Files are ready in S3 at: source/{project_name}/{task_name}/")
    
    # Clean up local files
    xml_path.unlink()
    manifest_path.unlink()
    logger.info(f"Removed local file: {xml_path}")
    logger.info(f"Removed local file: {manifest_path}")


def classify_tasks(
    s3_scan_results: List[Dict[str, Any]],
    existing_cvat_tasks: set
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Classify tasks into three categories based on status.
    
    Args:
        s3_scan_results: List of S3 scan results with file status
        existing_cvat_tasks: Set of existing CVAT task names
        
    Returns:
        Tuple of (need_upload, ready_for_import, already_complete)
        - need_upload: Tasks missing support files
        - ready_for_import: Tasks with files but not in CVAT
        - already_complete: Tasks already imported to CVAT
    """
    
    need_upload = []
    ready_for_import = []
    already_complete = []
    
    for result in s3_scan_results:
        project_name = result['project_name']
        task_name = result['task_name']
        has_manifest = result['has_manifest']
        has_xml = result['has_ui_annotations']
        
        # Check if both files exist
        both_files_exist = has_manifest and has_xml
        in_cvat = task_name in existing_cvat_tasks
        
        if not both_files_exist:
            need_upload.append(result)  # Path A: Missing files
            
        elif both_files_exist and not in_cvat:
            ready_for_import.append(result)  # Path B: Files ready but not in CVAT
            
        else:
            already_complete.append(result)  # Already complete
    
    return need_upload, ready_for_import, already_complete


def auto_import_workflow(
    s3_manager: S3Manager,
    cvat_manager: CVATManager,
    cloud_storage_name: str = "Seaweedfs_S3",
    dry_run: bool = False,
    max_upload: int = 20,
    max_import: int = 20,
    base_dir: Path = Path("../data"),
    yaml_path: Path = Path("setting/ui_labelmap.yaml"),
) -> Dict[str, Any]:
    """
    Automated import workflow from S3 to CVAT.
    
    Scans S3 for tasks, generates missing files, and imports to CVAT.
    
    Args:
        s3_manager: S3Manager instance
        cvat_manager: CVATManager instance
        cloud_storage_name: Name of cloud storage in CVAT
        dry_run: If True, only show what would be done
        max_upload: Maximum number of file uploads to perform
        max_import: Maximum number of CVAT imports to perform
        base_dir: Base directory for temporary files
        yaml_path: Path to label mapping YAML file
        
    Returns:
        Dict with workflow statistics:
        - total_scanned: Total tasks found in S3
        - existing_in_cvat: Tasks already in CVAT
        - need_upload: Tasks needing file upload
        - ready_for_import: Tasks ready for import
        - already_complete: Tasks already complete
        - uploaded: Number of tasks uploaded
        - imported: Number of tasks imported
        - failed: Number of failed operations
        - failed_tasks: List of failed task details
    """
    
    logger.info("=" * 80)
    logger.info("Starting Automated Import Workflow")
    logger.info("=" * 80)
    
    # Step 1: Scan S3
    logger.info("Step 1: Scanning S3 for tasks...")
    s3_scan_results = s3_manager.scan_for_missing_files()
    logger.info(f"Found {len(s3_scan_results)} tasks in S3")
    logger.info("")
    
    # Step 2: Get existing CVAT tasks
    logger.info("Step 2: Fetching existing CVAT tasks...")
    existing_cvat_tasks = cvat_manager.get_existing_tasks()
    logger.info(f"Found {len(existing_cvat_tasks)} tasks in CVAT")
    logger.info("")
    
    # Step 3: Classify tasks
    logger.info("Step 3: Classifying tasks...")
    need_upload, ready_for_import, already_complete = classify_tasks(
        s3_scan_results, existing_cvat_tasks
    )
    
    # Limit by max parameters
    if len(need_upload) > max_upload: need_upload = need_upload[:max_upload]
    if len(ready_for_import) > max_import: ready_for_import = ready_for_import[:max_import]
    
    logger.info(f"Classification results:")
    logger.info(f"  Need file upload (Path A): {len(need_upload)}")
    logger.info(f"  Ready for CVAT import (Path B): {len(ready_for_import)}")
    logger.info(f"  Already complete: {len(already_complete)}")
    logger.info("")
    
    # Print details
    if need_upload:
        logger.info("Tasks needing file upload (Path A):")
        for task in need_upload:
            logger.info(f"  - {task['project_name']}/{task['task_name']} ({task['file_status']})")
        logger.info("")
    
    if ready_for_import:
        logger.info("Tasks ready for CVAT import (Path B):")
        for task in ready_for_import:
            logger.info(f"  - {task['project_name']}/{task['task_name']}")
        logger.info("")
    
    if dry_run:
        logger.info("DRY RUN mode - No actual operations will be performed")
        return {
            "total_scanned": len(s3_scan_results),
            "existing_in_cvat": len(existing_cvat_tasks),
            "need_upload": len(need_upload),
            "ready_for_import": len(ready_for_import),
            "already_complete": len(already_complete),
            "uploaded": 0,
            "imported": 0,
            "failed": 0,
            "dry_run": True
        }
    
    # Statistics
    uploaded = 0
    imported = 0
    failed = 0
    failed_tasks = []
    
    # Path A: Upload missing files to S3
    if need_upload:
        logger.info("=" * 80)
        logger.info("PATH A: Uploading missing files")
        logger.info("=" * 80)
        
        for i, task in enumerate(need_upload, 1):
            project_name = task['project_name']
            task_name = task['task_name']
            logger.info(f"[{i}/{len(need_upload)}] Processing {project_name}/{task_name}...")
            logger.info(f"  Status: {task['file_status']}")
            
            try:
                # Upload with support files
                upload_workflow(
                    s3_manager=s3_manager,
                    base_dir=base_dir,
                    yaml_path=yaml_path,
                    project_name=project_name,
                    task_name=task_name,
                    cvat_task_name=task_name,
                    max_workers=4,
                    upload_to_s3=True,
                    skip_existing=True
                )
                
                uploaded += 1
                logger.info(f"✓ Successfully uploaded files for {project_name}/{task_name}")
                logger.info("")
                
            except Exception as e:
                failed += 1
                failed_tasks.append((project_name, task_name, f"Upload failed: {e}"))
                logger.error(f"✗ Failed to upload files for {project_name}/{task_name}: {e}")
                logger.info("")
    
    # Path B: Import to CVAT
    if ready_for_import:
        logger.info("=" * 80)
        logger.info("PATH B: Importing to CVAT")
        logger.info("=" * 80)
        
        for i, task in enumerate(ready_for_import, 1):
            project_name = task['project_name']
            task_name = task['task_name']
            logger.info(f"[{i}/{len(ready_for_import)}] Importing {project_name}/{task_name}...")
            
            try:
                import_task_workflow(
                    s3_manager=s3_manager,
                    cvat_manager=cvat_manager,
                    project_name=project_name,
                    task_name=task_name,
                    cloud_storage_name=cloud_storage_name,
                    s3_project_name=project_name,
                    s3_task_name=task_name
                )
                
                imported += 1
                logger.info(f"✓ Successfully imported {project_name}/{task_name}")
                logger.info("")
                
            except Exception as e:
                failed += 1
                failed_tasks.append((project_name, task_name, f"Import failed: {e}"))
                logger.error(f"✗ Failed to import {project_name}/{task_name}: {e}")
                logger.info("")
    
    # Summary
    logger.info("=" * 80)
    logger.info("Import Workflow Summary")
    logger.info("=" * 80)
    logger.info(f"Total tasks scanned in S3: {len(s3_scan_results)}")
    logger.info(f"Existing tasks in CVAT: {len(existing_cvat_tasks)}")
    logger.info(f"Already complete: {len(already_complete)}")
    logger.info("")
    logger.info(f"Path A (File Upload):")
    logger.info(f"  Needed: {len(need_upload)}")
    logger.info(f"  Uploaded: {uploaded}")
    logger.info("")
    logger.info(f"Path B (CVAT Import):")
    logger.info(f"  Ready: {len(ready_for_import)}")
    logger.info(f"  Imported: {imported}")
    logger.info("")
    logger.info(f"Total failed: {failed}")
    
    if failed_tasks:
        logger.info("")
        logger.info("Failed tasks:")
        for project_name, task_name, error in failed_tasks:
            logger.info(f"  - {project_name}/{task_name}: {error}")
    
    logger.info("=" * 80)
    
    return {
        "total_scanned": len(s3_scan_results),
        "existing_in_cvat": len(existing_cvat_tasks),
        "need_upload": len(need_upload),
        "ready_for_import": len(ready_for_import),
        "already_complete": len(already_complete),
        "uploaded": uploaded,
        "imported": imported,
        "failed": failed,
        "failed_tasks": failed_tasks
    }
