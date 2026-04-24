import logging
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from cvat_sdk import make_client
from cvat_sdk.api_client.models import (
    AnnotationFileRequest,
    DataRequest,
    TaskWriteRequest,
)

logger = logging.getLogger(__name__)


@dataclass
class CVATConfig:
    host: str
    username: str
    password: str


@dataclass
class TaskCreationResult:
    task_id: int
    task_name: str
    project_id: int
    image_count: int
    annotation_imported: bool
    annotation_error: Optional[str] = None


class CVATManager:
    def __init__(
        self,
        host: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None
    ) -> None:

        self.host = host or os.getenv("CVAT_HOST", "")
        self.username = username or os.getenv("CVAT_USERNAME", "")
        self.password = password or os.getenv("CVAT_PASSWORD", "")
        
        # Validate required parameters
        missing = [
            name for name, value in [
                ("CVAT_HOST", self.host),
                ("CVAT_USERNAME", self.username),
                ("CVAT_PASSWORD", self.password)
            ]
            if not value
        ]
        
        if missing:
            raise ValueError(f"Missing required CVAT parameters: {', '.join(missing)}")
        
        logger.info(f"CVATManager initialized - Host: {self.host}, Username: {self.username}")
    
    def find_project_id(self, client: Any, project_name: str) -> int:
        """
        Find project ID by name.
        
        Args:
            client: CVAT client instance
            project_name: Name of the project to find
            
        Returns:
            Project ID
            
        Raises:
            ValueError: If project not found
        """
        logger.info(f"Looking for project '{project_name}'")
        
        response = client.api_client.projects_api.list()
        projects_data = response[0] if isinstance(response, tuple) else response
        
        for project in projects_data.results:
            if project.name == project_name:
                logger.info(f"Found project (ID: {project.id})")
                return project.id
        
        raise ValueError(f"Project '{project_name}' not found")
    
    def find_cloud_storage_id(
        self,
        client: Any,
        storage_name: str
    ) -> Tuple[int, str]:
        """
        Find cloud storage ID and resource name by display name.
        
        Args:
            client: CVAT client instance
            storage_name: Display name of the cloud storage
            
        Returns:
            Tuple of (storage_id, resource_name)
            
        Raises:
            ValueError: If cloud storage not found
        """
        logger.info(f"Looking for cloud storage '{storage_name}'")
        
        response = client.api_client.cloudstorages_api.list()
        storages_data = response[0] if isinstance(response, tuple) else response
        
        for storage in storages_data.results:
            if storage.display_name == storage_name:
                logger.info(f"Found cloud storage (ID: {storage.id})")
                
                resource_name = getattr(storage, "resource", None) or ""
                logger.info(f"Cloud Storage Resource: {resource_name}")
                
                specific_attrs = getattr(storage, "specific_attributes", None)
                logger.info(f"Cloud Storage Attributes: {specific_attrs}")
                
                return storage.id, resource_name
        
        raise ValueError(f"Cloud storage '{storage_name}' not found")
    
    def create_task(self, client: Any, task_name: str, project_id: int) -> int:
        """
        Create a new task in CVAT.
        
        Args:
            client: CVAT client instance
            task_name: Name for the new task
            project_id: ID of the project to create task in
            
        Returns:
            Created task ID
        """
        logger.info(f"Creating task '{task_name}'")
        
        task_spec = TaskWriteRequest(name=task_name, project_id=project_id)
        response = client.api_client.tasks_api.create(task_spec)
        
        task_data = response[0] if isinstance(response, tuple) else response
        task_id = task_data.id
        
        logger.info(f"Task created (ID: {task_id})")
        return task_id
    
    def attach_data_from_cloud_storage(
        self,
        client: Any,
        task_id: int,
        cloud_storage_id: int,
        manifest_path: str,
        image_quality: int = 70
    ) -> None:
        """
        Attach data from cloud storage to a task.
        
        Args:
            client: CVAT client instance
            task_id: Target task ID
            cloud_storage_id: ID of the cloud storage
            manifest_path: Path to manifest file in cloud storage
            image_quality: JPEG compression quality (0-100)
        """
        logger.info("Attaching data from cloud storage")
        logger.info(f"  Using manifest: {manifest_path}")
        
        data_spec = DataRequest(
            image_quality=image_quality,
            cloud_storage_id=cloud_storage_id,
            server_files=[manifest_path],
            use_cache=True,
            sorting_method="predefined"
        )
        
        client.api_client.tasks_api.create_data(id=task_id, data_request=data_spec)
        logger.info("Data attachment request sent")
    
    def wait_for_task_ready(
        self,
        client: Any,
        task_id: int,
        max_wait: int = 120
    ) -> Tuple[bool, int]:
        """
        Wait for task data processing to complete.
        
        Args:
            client: CVAT client instance
            task_id: Task ID to monitor
            max_wait: Maximum wait time in seconds
            
        Returns:
            Tuple of (success, image_count)
        """
        logger.info("Waiting for CVAT to process images...")
        
        waited = 0
        while waited < max_wait:
            response = client.api_client.tasks_api.retrieve_status(task_id)
            status = response[0] if isinstance(response, tuple) else response
            
            state = str(status.state).strip()
            message = status.message or "Processing..."
            
            if "finished" in state.lower():
                logger.info(f"Status: {state}")
                
                task_response = client.api_client.tasks_api.retrieve(task_id)
                task = task_response[0] if isinstance(task_response, tuple) else task_response
                
                logger.info(f"Task ready with {task.size} images")
                return True, task.size
            
            elif "fail" in state.lower():
                logger.error(f"Status: {state}")
                logger.error(f"Error: {message}")
                raise RuntimeError(f"Task creation failed: {message}")
            
            else:
                logger.debug(f"Status: {state} - {message}")
            
            time.sleep(3)
            waited += 3
        
        logger.warning("  ⚠ Timeout waiting for task, please check CVAT UI")
        return False, 0
    
    def import_annotations(
        self,
        client: Any,
        task_id: int,
        xml_file: Optional[Path] = None,
        xml_data: Optional[bytes] = None,
        format: str = "CVAT 1.1"
    ) -> Tuple[bool, Optional[str]]:
        """
        Import annotations to a task.
        
        Args:
            client: CVAT client instance
            task_id: Target task ID
            xml_file: Path to annotation XML file
            xml_data: Annotation XML as bytes (alternative to xml_file)
            format: Annotation format (default: "CVAT 1.1")
            
        Returns:
            Tuple of (success, error_message)
        """
        logger.info("Importing pre-annotations...")
        
        temp_file = None
        temp_path = None
        
        try:
            # Handle bytes data by writing to temp file
            if xml_data:
                temp_file = tempfile.NamedTemporaryFile(
                    mode="wb", suffix=".xml", delete=False
                )
                temp_path = Path(temp_file.name)
                temp_file.write(xml_data)
                temp_file.close()
                xml_file = temp_path
            
            # Validate file exists
            if not xml_file or not xml_file.exists():
                error_msg = f"Annotation file not found: {xml_file}"
                logger.warning(error_msg)
                return False, error_msg
            
            # Import to CVAT
            with open(xml_file, "rb") as f:
                annotation_request = AnnotationFileRequest(annotation_file=f)
                client.api_client.tasks_api.create_annotations(
                    id=task_id,
                    format=format,
                    annotation_file_request=annotation_request,
                    _content_type="multipart/form-data"
                )
            
            logger.info("Pre-annotations imported successfully")
            return True, None
        
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Pre-annotation import failed: {error_msg}")
            logger.info("Tips:")
            logger.info("  Check if image names in XML match task image paths")
            logger.info("  Check if labels in XML match project labels")
            return False, error_msg
        
        finally:
            # Clean up temp file
            if temp_path and temp_path.exists():
                try:
                    temp_path.unlink()
                    logger.debug("Cleaned up temp file")
                except Exception as e:
                    logger.warning(f"Failed to clean up temp file: {e}")
    
    def create_task_with_cloud_storage(
        self,
        project_name: str,
        task_name: str,
        cloud_storage_name: str,
        manifest_path: str,
        xml_data: Optional[bytes] = None,
        xml_file: Optional[Path] = None,
        image_quality: int = 70,
        max_wait: int = 120
    ) -> TaskCreationResult:
        """
        Create a complete task from cloud storage with annotations.
        
        Args:
            project_name: Name of the CVAT project
            task_name: Name for the new task
            cloud_storage_name: Name of the cloud storage
            manifest_path: Path to manifest file in cloud storage
            xml_data: Annotation XML as bytes
            xml_file: Path to annotation XML file
            image_quality: JPEG compression quality (0-100)
            max_wait: Maximum wait time for task processing
            
        Returns:
            TaskCreationResult with task details
        """
        logger.info("=" * 60)
        logger.info("Creating CVAT Task from Cloud Storage")
        logger.info("=" * 60)
        
        with make_client(host=self.host, credentials=(self.username, self.password)) as client:
            logger.info("Connected to CVAT")
            
            # Find project
            project_id = self.find_project_id(client, project_name)
            
            # Find cloud storage
            cloud_storage_id, cloud_prefix = self.find_cloud_storage_id(
                client, cloud_storage_name
            )
            
            # Create task
            task_id = self.create_task(client, task_name, project_id)
            
            # Attach data
            logger.info(f"Manifest path: {manifest_path}")
            logger.info(
                f"CVAT will look for files at: {cloud_prefix}/{manifest_path} "
                f"+ (path from manifest)"
            )
            
            self.attach_data_from_cloud_storage(
                client, task_id, cloud_storage_id, manifest_path, image_quality
            )
            
            # Wait for ready
            success, image_count = self.wait_for_task_ready(client, task_id, max_wait)
            
            # Import annotations
            annotation_imported = False
            annotation_error = None
            
            if xml_data or xml_file:
                annotation_imported, annotation_error = self.import_annotations(
                    client, task_id, xml_file=xml_file, xml_data=xml_data
                )
            
            # Complete
            logger.info("=" * 60)
            logger.info("Completed!")
            logger.info("=" * 60)
            logger.info(f"Task ID: {task_id}")
            logger.info(f"Task name: {task_name}")
            logger.info(f"CVAT URL: {self.host}/tasks/{task_id}")
            logger.info(f"Project URL: {self.host}/projects/{project_id}")
            logger.info("=" * 60)
            
            return TaskCreationResult(
                task_id=task_id,
                task_name=task_name,
                project_id=project_id,
                image_count=image_count,
                annotation_imported=annotation_imported,
                annotation_error=annotation_error
            )
    
    def get_existing_tasks(self) -> Set[str]:
        """
        Get set of all existing task names in CVAT.
        
        Returns:
            Set of task names
        """
        existing_tasks = set()
        
        try:
            with make_client(host=self.host, credentials=(self.username, self.password)) as client:
                # Get all projects
                projects_response = client.api_client.projects_api.list()
                projects_data = (
                    projects_response[0] if isinstance(projects_response, tuple)
                    else projects_response
                )
                
                # For each project, get all tasks
                for project in projects_data.results:
                    tasks_response = client.api_client.tasks_api.list(project_id=project.id)
                    tasks_data = (
                        tasks_response[0] if isinstance(tasks_response, tuple)
                        else tasks_response
                    )
                    
                    for task in tasks_data.results:
                        existing_tasks.add(task.name)
            
            return existing_tasks
        
        except Exception as e:
            logger.error(f"Failed to fetch CVAT tasks: {e}")
            return set()
    
    def get_all_tasks_with_details(self) -> List[Dict[str, Any]]:
        """
        Get detailed information about all tasks in CVAT.
        
        Returns:
            List of dicts with task details:
            - task_id: Task ID
            - task_name: Task name
            - project_id: Project ID
            - project_name: Project name
        """
        tasks_info = []
        
        try:
            with make_client(host=self.host, credentials=(self.username, self.password)) as client:
                # Get all projects
                projects_response = client.api_client.projects_api.list()
                projects_data = (
                    projects_response[0] if isinstance(projects_response, tuple)
                    else projects_response
                )
                
                # For each project, get all tasks
                for project in projects_data.results:
                    project_id = project.id
                    project_name = project.name
                    
                    tasks_response = client.api_client.tasks_api.list(project_id=project_id)
                    tasks_data = (
                        tasks_response[0] if isinstance(tasks_response, tuple)
                        else tasks_response
                    )
                    
                    for task in tasks_data.results:
                        tasks_info.append({
                            "task_id": task.id,
                            "task_name": task.name,
                            "project_id": project_id,
                            "project_name": project_name
                        })
            
            return tasks_info
        
        except Exception as e:
            logger.error(f"Failed to fetch CVAT tasks with details: {e}")
            return []
    
    def get_jobs_for_task(
        self,
        task_id: int,
        stage: Optional[str] = None,
        state: Optional[str] = None
    ) -> List[Any]:
        """
        Get jobs for a specific task with optional filters.
        
        Args:
            task_id: Task ID
            stage: Optional stage filter (e.g., "annotation", "acceptance")
            state: Optional state filter (e.g., "new", "in progress", "completed")
            
        Returns:
            List of job objects
        """
        try:
            with make_client(host=self.host, credentials=(self.username, self.password)) as client:
                # Build API call with filters
                if stage and state:
                    jobs_response = client.api_client.jobs_api.list(
                        task_id=task_id, stage=stage, state=state
                    )
                elif stage:
                    jobs_response = client.api_client.jobs_api.list(
                        task_id=task_id, stage=stage
                    )
                elif state:
                    jobs_response = client.api_client.jobs_api.list(
                        task_id=task_id, state=state
                    )
                else:
                    jobs_response = client.api_client.jobs_api.list(task_id=task_id)
                
                jobs_data = (
                    jobs_response[0] if isinstance(jobs_response, tuple)
                    else jobs_response
                )
                
                return list(jobs_data.results) if jobs_data else []
        
        except Exception as e:
            logger.error(f"Failed to fetch jobs for task {task_id}: {e}")
            return []
    
    def get_job_annotations(self, job_id: int) -> Optional[Any]:
        """
        Get annotations for a specific job.
        
        Args:
            job_id: Job ID
            
        Returns:
            Annotations object or None if failed
        """
        try:
            with make_client(host=self.host, credentials=(self.username, self.password)) as client:
                annotations_response = client.api_client.jobs_api.retrieve_annotations(job_id)
                
                annotations = (
                    annotations_response[0] if isinstance(annotations_response, tuple)
                    else annotations_response
                )
                
                return annotations
        
        except Exception as e:
            logger.error(f"Failed to fetch annotations for job {job_id}: {e}")
            return None
    
    def get_task_labels(self, task_id: int) -> Dict[int, str]:
        """
        Get label mapping (label_id -> label_name) from a task.
        
        Args:
            task_id: Task ID
            
        Returns:
            Dict mapping label IDs to label names
        """
        try:
            with make_client(host=self.host, credentials=(self.username, self.password)) as client:
                # Get labels for this task
                labels_response = client.api_client.labels_api.list(task_id=task_id)
                
                labels_data = (
                    labels_response[0] if isinstance(labels_response, tuple)
                    else labels_response
                )
                
                # Build label mapping
                label_mapping = {}
                if labels_data and hasattr(labels_data, "results"):
                    for label in labels_data.results:
                        label_mapping[label.id] = label.name
                    
                    logger.info(
                        f"Retrieved {len(label_mapping)} labels from task {task_id}: "
                        f"{label_mapping}"
                    )
                else:
                    logger.warning(f"Task {task_id} has no labels in response")
                
                return label_mapping
        
        except Exception as e:
            logger.error(f"Failed to get labels for task {task_id}: {e}")
            return {}
    
    def delete_task(self, task_id: int) -> bool:
        """
        Delete a task from CVAT.
        
        This will also delete all associated jobs and annotations.
        
        Args:
            task_id: Task ID to delete
            
        Returns:
            True if deletion succeeded, False otherwise
        """
        try:
            with make_client(host=self.host, credentials=(self.username, self.password)) as client:
                client.api_client.tasks_api.destroy(task_id)
                logger.info(f"Deleted CVAT task {task_id}")
                return True
        
        except Exception as e:
            logger.error(f"Failed to delete task {task_id}: {e}")
            return False
