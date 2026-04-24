import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)


@dataclass
class UploadTask:
    local_path: Path
    s3_key: str
    file_type: str  # 'image' or 'label'


@dataclass
class UploadResult:
    total: int = 0
    success: int = 0
    skipped: int = 0
    failed: int = 0
    failed_files: List[Tuple[str, str]] = field(default_factory=list)


class S3Manager:
    def __init__(
        self,
        endpoint_url: Optional[str] = None,
        access_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        bucket_name: Optional[str] = None
    ) -> None:
        """
        Initialize S3Manager with credentials.
        
        Args:
            endpoint_url: S3 endpoint URL (defaults to S3_ENDPOINT env var)
            access_key: Access key ID (defaults to ACCESS_KEY env var)
            secret_key: Secret access key (defaults to SECRET_KEY env var)
            bucket_name: Bucket name (defaults to BUCKET_NAME env var)
            
        Raises:
            ValueError: If required parameters are missing
        """
        self.endpoint_url = endpoint_url or os.getenv("S3_ENDPOINT")
        self.access_key = access_key or os.getenv("ACCESS_KEY")
        self.secret_key = secret_key or os.getenv("SECRET_KEY")
        self.bucket_name = bucket_name or os.getenv("BUCKET_NAME")
        
        # Validate required parameters
        missing = [
            name for name, value in [
                ("S3_ENDPOINT", self.endpoint_url),
                ("ACCESS_KEY", self.access_key),
                ("SECRET_KEY", self.secret_key),
                ("BUCKET_NAME", self.bucket_name)
            ]
            if not value
        ]
        
        if missing:
            raise ValueError(f"Missing required S3 parameters: {', '.join(missing)}")
        
        # Create S3 client
        self.client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=self.access_key,
            aws_secret_access_key=self.secret_key,
            config=Config(s3={"addressing_style": "path"})
        )
        
        logger.info(
            f"S3Manager initialized - Endpoint: {self.endpoint_url}, "
            f"Bucket: {self.bucket_name}"
        )
    
    def check_file_exists(self, s3_key: str) -> bool:
        """
        Check if a file exists in S3.
        
        Args:
            s3_key: S3 object key
            
        Returns:
            True if file exists, False otherwise
        """
        try:
            self.client.head_object(Bucket=self.bucket_name, Key=s3_key)
            return True
        except ClientError:
            return False
    
    def upload_file(
        self,
        local_path: Path,
        s3_key: str,
        skip_existing: bool = True
    ) -> Tuple[bool, Optional[str]]:
        """
        Upload a local file to S3.
        
        Args:
            local_path: Path to local file
            s3_key: Destination S3 object key
            skip_existing: Skip if file already exists in S3
            
        Returns:
            Tuple of (success, error_message)
            - (True, "already_exists") if file exists and skip_existing=True
            - (True, None) if upload succeeded
            - (False, error_message) if upload failed
        """
        try:
            if skip_existing and self.check_file_exists(s3_key):
                return True, "already_exists"
            
            self.client.upload_file(str(local_path), self.bucket_name, s3_key)
            return True, None
        except Exception as e:
            return False, str(e)
    
    def download_file(self, s3_key: str, local_path: Path) -> bool:
        """
        Download a file from S3 to local filesystem.
        
        Args:
            s3_key: S3 object key
            local_path: Destination local path
            
        Returns:
            True if download succeeded, False otherwise
        """
        try:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            self.client.download_file(self.bucket_name, s3_key, str(local_path))
            return True
        except Exception as e:
            logger.error(f"Failed to download {s3_key}: {e}")
            return False
    
    def download_object(self, s3_key: str) -> Optional[bytes]:
        """
        Download object content directly to memory.
        
        Args:
            s3_key: S3 object key
            
        Returns:
            File content as bytes, or None if download failed
        """
        try:
            response = self.client.get_object(Bucket=self.bucket_name, Key=s3_key)
            return response["Body"].read()
        except Exception as e:
            logger.error(f"Failed to download {s3_key}: {e}")
            return None
    
    def upload_object(
        self,
        s3_key: str,
        data: bytes,
        skip_existing: bool = True
    ) -> bool:
        """
        Upload bytes directly to S3.
        
        Args:
            s3_key: S3 object key
            data: Data to upload as bytes
            skip_existing: Skip if file already exists
            
        Returns:
            True if upload succeeded, False otherwise
        """
        try:
            if skip_existing and self.check_file_exists(s3_key):
                logger.info(f"File already exists, skipping: {s3_key}")
                return True
            
            self.client.put_object(Bucket=self.bucket_name, Key=s3_key, Body=data)
            logger.info(f"Uploaded: {s3_key}")
            return True
        except Exception as e:
            logger.error(f"Failed to upload {s3_key}: {e}")
            return False
    
    def delete_object(self, s3_key: str) -> bool:
        """
        Delete a single object from S3.
        
        Args:
            s3_key: S3 object key
            
        Returns:
            True if deletion succeeded, False otherwise
        """
        try:
            self.client.delete_object(Bucket=self.bucket_name, Key=s3_key)
            logger.debug(f"Deleted: {s3_key}")
            return True
        except Exception as e:
            logger.error(f"Failed to delete {s3_key}: {e}")
            return False
    
    def delete_objects_batch(
        self,
        s3_keys: List[str],
        batch_size: int = 1000
    ) -> Tuple[int, int]:
        """
        Delete multiple objects in batches.
        
        S3 allows max 1000 objects per batch delete request.
        
        Args:
            s3_keys: List of S3 object keys to delete
            batch_size: Number of objects per batch (max 1000)
            
        Returns:
            Tuple of (success_count, failed_count)
        """
        success_count = 0
        failed_count = 0
        total = len(s3_keys)
        
        logger.info(f"Deleting {total} objects in batches of {batch_size}...")
        
        try:
            for i in range(0, total, batch_size):
                batch = s3_keys[i:i + batch_size]
                objects_to_delete = [{"Key": key} for key in batch]
                
                try:
                    response = self.client.delete_objects(
                        Bucket=self.bucket_name,
                        Delete={"Objects": objects_to_delete, "Quiet": True}
                    )
                    
                    deleted = response.get("Deleted", [])
                    errors = response.get("Errors", [])
                    
                    success_count += len(deleted)
                    failed_count += len(errors)
                    
                    if errors:
                        for error in errors:
                            logger.error(
                                f"Delete error for {error.get('Key')}: "
                                f"{error.get('Message')}"
                            )
                    
                    # Progress logging every 5000 objects
                    if (i + batch_size) % 5000 == 0:
                        logger.info(f"  Progress: {min(i + batch_size, total)}/{total}")
                
                except Exception as e:
                    logger.error(f"Batch delete failed for batch starting at {i}: {e}")
                    failed_count += len(batch)
            
            logger.info(f"Delete complete: {success_count} succeeded, {failed_count} failed")
            return success_count, failed_count
        
        except Exception as e:
            logger.error(f"Failed to delete objects: {e}")
            return success_count, failed_count
    
    def list_objects(self, prefix: str, suffix: str = "") -> List[str]:
        """
        List objects with given prefix and optional suffix.
        
        Args:
            prefix: S3 key prefix to filter by
            suffix: Optional file extension suffix (e.g., ".json")
            
        Returns:
            Sorted list of matching S3 keys
        """
        try:
            objects = []
            paginator = self.client.get_paginator("list_objects_v2")
            
            for page in paginator.paginate(Bucket=self.bucket_name, Prefix=prefix):
                if "Contents" not in page:
                    continue
                
                for obj in page["Contents"]:
                    key = obj["Key"]
                    if suffix and not key.endswith(suffix):
                        continue
                    objects.append(key)
            
            return sorted(objects)
        except Exception as e:
            logger.error(f"Failed to list objects with prefix {prefix}: {e}")
            return []
    
    def upload_tasks_parallel(
        self,
        tasks: List[UploadTask],
        task_type: str,
        max_workers: int = 10,
        skip_existing: bool = True
    ) -> UploadResult:
        """
        Upload multiple files in parallel using thread pool.
        
        Args:
            tasks: List of UploadTask to execute
            task_type: Description of task type for logging
            max_workers: Number of parallel workers
            skip_existing: Skip files that already exist in S3
            
        Returns:
            UploadResult with statistics
        """
        start_time = time.time()
        result = UploadResult(total=len(tasks))
        
        if not tasks:
            logger.info(f"No {task_type} to upload")
            return result
        
        logger.info(f"Starting to upload {len(tasks)} {task_type} with {max_workers} workers")
        
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_task = {
                executor.submit(
                    self.upload_file, task.local_path, task.s3_key, skip_existing
                ): task
                for task in tasks
            }
            
            completed = 0
            for future in as_completed(future_to_task):
                task = future_to_task[future]
                completed += 1
                
                try:
                    success, error = future.result()
                    
                    if success:
                        if error == "already_exists":
                            result.skipped += 1
                            if completed % 100 == 0:
                                logger.debug(
                                    f"Progress: {completed}/{len(tasks)} - "
                                    f"Skipped: {task.local_path.name}"
                                )
                        else:
                            result.success += 1
                            if completed % 100 == 0:
                                logger.info(
                                    f"Progress: {completed}/{len(tasks)} - "
                                    f"Uploaded: {task.local_path.name}"
                                )
                    else:
                        result.failed += 1
                        result.failed_files.append((str(task.local_path), error or "Unknown error"))
                        logger.error(f"Upload failed: {task.local_path.name} - {error}")
                
                except Exception as e:
                    result.failed += 1
                    result.failed_files.append((str(task.local_path), str(e)))
                    logger.error(f"Task execution error: {task.local_path.name} - {e}")
        
        elapsed = time.time() - start_time
        
        logger.info(f"Completed upload of {task_type}:")
        logger.info(f"- Total: {result.total}")
        logger.info(f"- Success: {result.success}")
        logger.info(f"- Skipped: {result.skipped}")
        logger.info(f"- Failed: {result.failed}")
        logger.info(f"- Time: {elapsed:.2f}s")
        
        if result.failed > 0:
            logger.warning("Failed files (first 5):")
            for path, error in result.failed_files[:5]:
                logger.warning(f"  - {Path(path).name}: {error}")
            
            if len(result.failed_files) > 5:
                logger.warning(f"  ... {len(result.failed_files) - 5} more failed")
        
        return result
    
    def collect_upload_tasks(
        self,
        base_path: Path,
        project_name: str,
        task_name: str
    ) -> Tuple[List[UploadTask], List[UploadTask]]:
        """
        Collect upload tasks from local directory structure.
        
        Expected structure:
        base_path/
            dataset1/
                image/
                    file1.jpg
                label/
                    file1.json
            dataset2/
                ...
        
        Args:
            base_path: Base directory containing dataset folders
            project_name: Project name for S3 key prefix
            task_name: Task name for S3 key prefix
            
        Returns:
            Tuple of (image_tasks, label_tasks)
        """
        image_exts = _normalize_extensions([".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"])
        label_exts = _normalize_extensions([".json"])
        
        image_tasks: List[UploadTask] = []
        label_tasks: List[UploadTask] = []
        
        # Iterate through dataset directories
        for dataset_dir in sorted(
            (p for p in base_path.iterdir() if p.is_dir()),
            key=lambda p: p.name
        ):
            for kind, exts, bucket in [
                ("image", image_exts, image_tasks),
                ("label", label_exts, label_tasks)
            ]:
                dir_path = dataset_dir / kind
                if not dir_path.is_dir():
                    continue
                
                # Collect files with matching extensions
                for file_path in sorted(
                    (p for p in dir_path.iterdir() if p.is_file()),
                    key=lambda p: p.name
                ):
                    if file_path.suffix.lower() not in exts:
                        continue
                    
                    s3_key = (
                        f"source/{project_name}/{task_name}/"
                        f"{dataset_dir.name}/{kind}/{file_path.name}"
                    )
                    
                    bucket.append(
                        UploadTask(
                            local_path=file_path,
                            s3_key=s3_key,
                            file_type=kind
                        )
                    )
        
        return image_tasks, label_tasks
    
    def get_all_tasks(self) -> List[Tuple[str, str]]:
        """
        Get all (project, task) pairs from S3 source directory.
        
        Scans the source/ prefix to find all project and task combinations.
        
        Returns:
            List of (project_name, task_name) tuples
        """
        tasks = []
        
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            
            # Get all projects under source/
            projects = set()
            for page in paginator.paginate(
                Bucket=self.bucket_name, Prefix="source/", Delimiter="/"
            ):
                if "CommonPrefixes" in page:
                    for prefix in page["CommonPrefixes"]:
                        project = prefix["Prefix"].split("/")[1]
                        projects.add(project)
            
            # For each project, get all tasks
            for project in sorted(projects):
                task_names = set()
                for page in paginator.paginate(
                    Bucket=self.bucket_name,
                    Prefix=f"source/{project}/",
                    Delimiter="/"
                ):
                    if "CommonPrefixes" in page:
                        for prefix in page["CommonPrefixes"]:
                            task = prefix["Prefix"].split("/")[2]
                            task_names.add(task)
                
                for task in sorted(task_names):
                    tasks.append((project, task))
            
            return tasks
        except Exception as e:
            logger.error(f"Failed to list tasks: {e}")
            return []
    
    def scan_for_missing_files(self) -> List[Dict[str, Any]]:
        """
        Scan S3 for tasks and check for missing manifest/annotation files.
        
        Only processes tasks that have upload completion markers.
        
        Returns:
            List of dicts with task info and file status:
            - project_name: Project name
            - task_name: Task name
            - file_status: Status description
            - has_manifest: Boolean
            - has_ui_annotations: Boolean
        """
        tasks = self.get_all_tasks()
        
        if not tasks:
            return []
        
        results = []
        skipped_count = 0
        
        for project_name, task_name in tasks:
            # Check for upload completion marker
            marker_key = f"source/{project_name}/{task_name}/_upload_complete.marker"
            has_marker = self.check_file_exists(marker_key)
            
            if not has_marker:
                skipped_count += 1
                logger.debug(
                    f"Skipping {project_name}/{task_name} - "
                    f"upload not complete (no marker file)"
                )
                continue
            
            # Check for required files
            manifest_key = f"source/{project_name}/{task_name}/manifest.jsonl"
            xml_key = f"source/{project_name}/{task_name}/ui_annotations.xml"
            
            has_manifest = self.check_file_exists(manifest_key)
            has_ui_annotations = self.check_file_exists(xml_key)
            
            # Determine file status
            if has_manifest and has_ui_annotations:
                file_status = "Both files present"
            elif has_manifest:
                file_status = "Missing ui_annotations.xml"
            elif has_ui_annotations:
                file_status = "Missing manifest.jsonl"
            else:
                file_status = "Both files missing"
            
            results.append({
                "project_name": project_name,
                "task_name": task_name,
                "file_status": file_status,
                "has_manifest": has_manifest,
                "has_ui_annotations": has_ui_annotations
            })
        
        if skipped_count > 0:
            logger.info(
                f"Skipped {skipped_count} tasks still being uploaded "
                f"(no completion marker)"
            )
        
        return results


def _normalize_extensions(extensions: Iterable[str]) -> Set[str]:
    """
    Normalize file extensions to lowercase with leading dot.
    
    Args:
        extensions: Iterable of extension strings
        
    Returns:
        Set of normalized extensions (e.g., {".jpg", ".png"})
    """
    normalized = set()
    for ext in extensions:
        ext = ext.strip().lower()
        if not ext:
            continue
        normalized.add(ext if ext.startswith(".") else f".{ext}")
    
    return normalized
