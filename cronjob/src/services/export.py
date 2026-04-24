import json
import logging
from collections import defaultdict
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

from ..managers.s3 import S3Manager

logger = logging.getLogger(__name__)


class ExportService:
    """
    Service for exporting CVAT annotations to S3.
    
    Handles the complete export workflow including:
    - Converting CVAT shapes to UI format
    - Merging with existing annotations
    - Copying files to done directory
    - Validation and cleanup
    """
    
    def __init__(self, s3_manager: S3Manager) -> None:
        """
        Initialize export service.
        
        Args:
            s3_manager: S3Manager instance for file operations
        """
        self.s3 = s3_manager
    
    def validate_task_export(
        self,
        project_name: str,
        task_name: str,
        job_results: List[Dict[str, Any]]
    ) -> bool:
        """
        Validate that all source files are accounted for in done directory.
        
        Args:
            project_name: Project name
            task_name: Task name
            job_results: List of job export results with file counts
            
        Returns:
            True if validation passed, False otherwise
        """
        logger.info(f"Validating export for task {project_name}/{task_name}...")
        
        # Count source files
        source_prefix = f"source/{project_name}/{task_name}/"
        source_images, source_labels = self._count_source_files(source_prefix)
        source_count = len(source_images) + len(source_labels)
        
        logger.info(
            f"  Source: {len(source_images)} images + {len(source_labels)} labels "
            f"= {source_count} files"
        )
        
        # Count done files
        done_count = sum(len(result.get("copied_files", [])) for result in job_results)
        logger.info(f"  Done: {done_count} files across {len(job_results)} jobs")
        
        # Validate
        if done_count == source_count:
            logger.info(f"  ✓ Validation passed: {done_count} == {source_count}")
            return True
        else:
            logger.error(f"  ✗ Validation failed: {done_count} != {source_count}")
            logger.error(f"  Missing or extra {abs(done_count - source_count)} files")
            return False
    
    def _count_source_files(self, source_prefix: str) -> Tuple[List[str], List[str]]:
        """
        Count source files by trying different directory structures.
        
        Args:
            source_prefix: S3 prefix for source directory
            
        Returns:
            Tuple of (image_keys, label_keys)
        """
        # Try with dataset layer first
        source_images = self.s3.list_objects(source_prefix + "dataset/image/")
        source_labels = self.s3.list_objects(source_prefix + "dataset/label/", suffix=".json")
        
        # Try without dataset layer
        if not source_images and not source_labels:
            logger.debug("No files found with dataset layer, trying direct structure...")
            source_images = self.s3.list_objects(source_prefix + "image/")
            source_labels = self.s3.list_objects(source_prefix + "label/", suffix=".json")
        
        # List all files as fallback
        if not source_images and not source_labels:
            logger.debug("No files found with direct structure, listing all files...")
            all_files = self.s3.list_objects(source_prefix)
            source_images = [
                f for f in all_files
                if any(f.endswith(ext) for ext in [".jpg", ".jpeg", ".png", ".bmp"])
            ]
            source_labels = [f for f in all_files if f.endswith(".json")]
        
        return source_images, source_labels
    
    def move_source_to_tmp(self, project_name: str, task_name: str) -> bool:
        """
        Move source directory to tmp directory.
        
        Performs atomic copy-then-delete operation:
        source/{project}/{task}/ -> tmp/{project}/{task}/
        
        Args:
            project_name: Project name
            task_name: Task name
            
        Returns:
            True if successful
        """
        logger.info(f"Moving source to tmp for {project_name}/{task_name}...")
        
        try:
            source_prefix = f"source/{project_name}/{task_name}/"
            tmp_prefix = f"tmp/{project_name}/{task_name}/"
            
            # List all files
            all_files = self.s3.list_objects(source_prefix)
            
            if not all_files:
                logger.warning(f"  No files found in {source_prefix}")
                return True
            
            logger.info(f"  Moving {len(all_files)} files...")
            
            # Phase 1: Copy to tmp
            moved_count, failed_count = self._copy_files_to_tmp(
                all_files, source_prefix, tmp_prefix
            )
            
            if failed_count > 0:
                logger.error(f"  Copy phase failed: {failed_count} files")
                return False
            
            # Phase 2: Delete source files
            logger.info(f"  Deleting {len(all_files)} source files...")
            deleted, delete_failed = self.s3.delete_objects_batch(all_files)
            
            if delete_failed > 0:
                logger.warning(f"  ⚠ {delete_failed} files failed to delete from source")
                return False
            
            logger.info(f"  ✓ Moved {moved_count}/{len(all_files)} files")
            return True
        
        except Exception as e:
            logger.error(f"Failed to move source to tmp: {e}")
            return False
    
    def _copy_files_to_tmp(
        self,
        all_files: List[str],
        source_prefix: str,
        tmp_prefix: str
    ) -> Tuple[int, int]:
        """
        Copy files from source to tmp directory.
        
        Args:
            all_files: List of source file keys
            source_prefix: Source prefix path
            tmp_prefix: Tmp prefix path
            
        Returns:
            Tuple of (moved_count, failed_count)
        """
        moved_count = 0
        failed_count = 0
        
        for source_key in all_files:
            relative_path = source_key[len(source_prefix):]
            tmp_key = tmp_prefix + relative_path
            
            try:
                data = self.s3.download_object(source_key)
                if data and self.s3.upload_object(tmp_key, data, skip_existing=False):
                    moved_count += 1
                    if moved_count % 100 == 0:
                        logger.info(f"    Copied: {moved_count}/{len(all_files)}")
                else:
                    failed_count += 1
                    logger.error(f"    Failed to copy: {source_key}")
            except Exception as e:
                failed_count += 1
                logger.error(f"    Error copying {source_key}: {e}")
        
        return moved_count, failed_count
    
    def convert_cvat_shapes_to_uiobjects(
        self,
        shapes: List[Any],
        image_width: int,
        image_height: int,
        cvat_label_mapping: Dict[int, str],
        ui_label_mapping: Dict[str, int]
    ) -> List[Dict[str, Any]]:
        """
        Convert CVAT shapes to uiobjects format.
        
        Converts CVAT's absolute pixel coordinates to normalized coordinates
        and maps CVAT label IDs to UI class IDs.
        
        Args:
            shapes: CVAT shape objects
            image_width: Image width in pixels
            image_height: Image height in pixels
            cvat_label_mapping: CVAT label_id -> label_name (e.g., {1: 'Person'})
            ui_label_mapping: UI label_name -> class_id (e.g., {'Person': 0})
            
        Returns:
            List of uiobjects with UI class_id
        """
        ui_objects = []
        
        logger.debug(f"Converting {len(shapes)} shapes (image: {image_width}x{image_height})")
        
        for idx, shape in enumerate(shapes):
            # Only support rectangles
            if str(shape.type).lower() != "rectangle":
                logger.debug(f"  Shape {idx}: Skipped (not rectangle, type={shape.type})")
                continue
            
            # Extract points (CVAT uses absolute coordinates: [xtl, ytl, xbr, ybr])
            points = shape.points
            if len(points) != 4:
                logger.warning(f"Invalid points for shape {shape.id}: {points}")
                continue
            
            xtl, ytl, xbr, ybr = points
            
            # Normalize coordinates
            x_min_norm = xtl / image_width
            y_min_norm = ytl / image_height
            x_max_norm = xbr / image_width
            y_max_norm = ybr / image_height
            
            # Get label_name from CVAT label_id
            label_name = cvat_label_mapping.get(shape.label_id, f"class_{shape.label_id}")
            
            # Convert to UI class_id
            class_id = ui_label_mapping.get(label_name, 0)
            
            logger.debug(
                f"  Shape {idx}: CVAT label_id={shape.label_id} -> "
                f"label_name='{label_name}' -> UI class_id={class_id}"
            )
            
            ui_objects.append({
                "class_id": class_id,
                "bbox": [x_min_norm, y_min_norm, x_max_norm, y_max_norm],
                "label_name": label_name,
                "confidence": 1.0  # CVAT annotations have confidence=1.0
            })
        
        logger.debug(f"Converted {len(ui_objects)}/{len(shapes)} shapes to uiobjects")
        return ui_objects
    
    def merge_uiobjects(
        self,
        existing_uiobjects: List[Dict[str, Any]],
        new_uiobjects: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Merge new uiobjects with existing template structure.
        
        Uses new_uiobjects from CVAT as the base and preserves template fields
        from existing uiobjects.
        
        Args:
            existing_uiobjects: Existing uiobjects with template fields
            new_uiobjects: New uiobjects from CVAT
            
        Returns:
            Merged uiobjects list
        """
        # Determine template from existing objects
        if existing_uiobjects:
            template = deepcopy(existing_uiobjects[0])
            # Remove fields that will be updated from CVAT
            for key in ["bbox", "class_id", "label_name", "confidence"]:
                template.pop(key, None)
        else:
            # Default template
            template = {
                "attribute": {"status": ""},
                "labeler_id": 0,
                "name": None,
                "track_id": -1,
                "uiobjects": []
            }
        
        # Merge
        merged = []
        for new_obj in new_uiobjects:
            merged_obj = deepcopy(template)
            merged_obj.update(new_obj)
            merged.append(merged_obj)
        
        return merged
    
    def get_job_frame_mapping(
        self,
        job_data: Any,
        project_name: str,
        task_name: str
    ) -> Dict[int, Tuple[str, str, int, int]]:
        """
        Get mapping from frame_id to label file information.
        
        Args:
            job_data: CVAT job data object
            project_name: Project name
            task_name: Task name
            
        Returns:
            Dict mapping frame_id to (label_s3_key, filename, width, height)
        """
        frame_mapping = {}
        
        start_frame = job_data.start_frame
        stop_frame = job_data.stop_frame
        
        logger.info(f"Job frame range: {start_frame} to {stop_frame}")
        
        # Get all label files
        prefix = f"source/{project_name}/{task_name}/"
        label_keys = sorted(self.s3.list_objects(prefix, suffix=".json"))
        
        logger.info(f"Found {len(label_keys)} label files in S3")
        
        # Map frames to label files
        for frame_id in range(start_frame, stop_frame + 1):
            if frame_id >= len(label_keys):
                continue
            
            label_key = label_keys[frame_id]
            parts = label_key.split("/")
            
            if len(parts) >= 6:
                dataset_name = parts[3]
                filename = parts[-1].replace(".json", "")
                
                # Get image dimensions
                image_width, image_height = self._get_image_dimensions(
                    project_name, task_name, dataset_name, filename
                )
                
                if image_width and image_height:
                    frame_mapping[frame_id] = (
                        label_key, filename, image_width, image_height
                    )
                    logger.debug(
                        f"Frame {frame_id} -> {label_key} ({image_width}x{image_height})"
                    )
                else:
                    logger.warning(f"Could not get dimensions for frame {frame_id}")
        
        logger.info(f"Successfully mapped {len(frame_mapping)} frames")
        return frame_mapping
    
    def _get_image_dimensions(
        self,
        project_name: str,
        task_name: str,
        dataset_name: str,
        filename: str
    ) -> Tuple[Optional[int], Optional[int]]:
        """
        Get image dimensions from S3.
        
        Args:
            project_name: Project name
            task_name: Task name
            dataset_name: Dataset name
            filename: Image filename without extension
            
        Returns:
            Tuple of (width, height) or (None, None) if failed
        """
        for ext in [".jpg", ".jpeg", ".png"]:
            image_key = f"source/{project_name}/{task_name}/{dataset_name}/image/{filename}{ext}"
            
            if self.s3.check_file_exists(image_key):
                try:
                    image_data = self.s3.download_object(image_key)
                    if image_data:
                        with Image.open(BytesIO(image_data)) as img:
                            return img.size
                except Exception as e:
                    logger.warning(f"Failed to get dimensions from {image_key}: {e}")
        
        return None, None
    
    def update_label_file_in_s3(
        self,
        s3_key: str,
        new_data: Dict[str, Any]
    ) -> bool:
        """
        Update a label JSON file in S3.
        
        Args:
            s3_key: S3 key for the label file
            new_data: New label data to write
            
        Returns:
            True if successful
        """
        try:
            json_bytes = json.dumps(new_data, indent=2).encode("utf-8")
            success = self.s3.upload_object(s3_key, json_bytes, skip_existing=False)
            
            if success:
                logger.info(f"Updated label file: {s3_key}")
            else:
                logger.error(f"Failed to update label file: {s3_key}")
            
            return success
        except Exception as e:
            logger.error(f"Error updating label file {s3_key}: {e}")
            return False
    
    def copy_and_update_job_to_done(
        self,
        job_id: int,
        job_data: Any,
        cvat_annotations: Any,
        project_name: str,
        task_name: str,
        cvat_label_mapping: Dict[int, str],
        ui_label_mapping: Dict[str, int],
        batch_size: int = 100
    ) -> Dict[str, Any]:
        """
        Copy job files from source to done directory and update labels.
        
        Args:
            job_id: CVAT job ID
            job_data: CVAT job data object
            cvat_annotations: CVAT annotations object
            project_name: Project name
            task_name: Task name
            cvat_label_mapping: CVAT label_id -> label_name
            ui_label_mapping: UI label_name -> class_id
            batch_size: Frames to process per batch
            
        Returns:
            Dict with stats (updated_count, failed_count, copied_files)
        """
        updated_count = 0
        failed_count = 0
        copied_files = []
        
        # Build frame mapping
        logger.info(f"Building frame mapping for job {job_id}...")
        frame_mapping = self.get_job_frame_mapping(job_data, project_name, task_name)
        
        if not frame_mapping:
            logger.error("Failed to build frame mapping")
            return {"updated_count": 0, "failed_count": 0, "copied_files": []}
        
        # Group shapes by frame
        frames_data: Dict[int, List[Any]] = defaultdict(list)
        for shape in cvat_annotations.shapes or []:
            frames_data[shape.frame].append(shape)
        
        logger.info(f"Found annotations for {len(frames_data)} frames")
        
        # Prepare batch processing
        frames_to_process = self._prepare_frames_for_processing(
            frames_data, frame_mapping
        )
        
        total_frames = len(frames_to_process)
        logger.info(f"Will process {total_frames} frames in batches of {batch_size}")
        
        # Process in batches
        for batch_start in range(0, total_frames, batch_size):
            batch_end = min(batch_start + batch_size, total_frames)
            batch = frames_to_process[batch_start:batch_end]
            
            logger.info(
                f"Processing batch {batch_start//batch_size + 1}/"
                f"{(total_frames + batch_size - 1)//batch_size} "
                f"(frames {batch_start+1}-{batch_end}/{total_frames})"
            )
            
            for frame_info in batch:
                result = self._process_single_frame(
                    frame_info, project_name, task_name, cvat_label_mapping,
                    ui_label_mapping
                )
                
                if result["success"]:
                    updated_count += 1
                    copied_files.extend(result["files"])
                else:
                    failed_count += 1
            
            logger.info(f"  Batch complete: {updated_count} updated, {failed_count} failed so far")
        
        logger.info(f"Job {job_id} complete: {updated_count}/{total_frames} frames processed")
        
        return {
            "updated_count": updated_count,
            "failed_count": failed_count,
            "copied_files": copied_files,
            "total_frames": total_frames
        }
    
    def _prepare_frames_for_processing(
        self,
        frames_data: Dict[int, List[Any]],
        frame_mapping: Dict[int, Tuple[str, str, int, int]]
    ) -> List[Dict[str, Any]]:
        """Prepare list of frames to process with all necessary data."""
        frames_to_process = []
        
        for frame_id, shapes in frames_data.items():
            if frame_id not in frame_mapping:
                logger.warning(f"Frame {frame_id} not in mapping, skipping")
                continue
            
            label_key, filename, image_width, image_height = frame_mapping[frame_id]
            frames_to_process.append({
                "frame_id": frame_id,
                "label_key": label_key,
                "filename": filename,
                "image_width": image_width,
                "image_height": image_height,
                "shapes": shapes
            })
        
        return frames_to_process
    
    def _process_single_frame(
        self,
        frame_info: Dict[str, Any],
        project_name: str,
        task_name: str,
        cvat_label_mapping: Dict[int, str],
        ui_label_mapping: Dict[str, int]
    ) -> Dict[str, Any]:
        """Process a single frame: copy files and update annotations."""
        frame_id = frame_info["frame_id"]
        label_key = frame_info["label_key"]
        filename = frame_info["filename"]
        image_width = frame_info["image_width"]
        image_height = frame_info["image_height"]
        shapes = frame_info["shapes"]
        
        copied_files = []
        
        try:
            # Extract dataset name from label_key
            task_prefix = f"source/{project_name}/{task_name}/"
            remaining = label_key[len(task_prefix):]
            dataset_name = remaining.split("/")[0] if "/" in remaining else str(frame_id)
            
            # Define paths
            source_image_key_base = label_key.replace("/label/", "/image/").replace(".json", "")
            done_image_key_base = f"done/{project_name}/{task_name}/{dataset_name}/image/{filename}"
            done_label_key = f"done/{project_name}/{task_name}/{dataset_name}/label/{filename}.json"
            
            # Copy image
            image_copied = self._copy_image_file(source_image_key_base, done_image_key_base)
            if image_copied:
                copied_files.append(image_copied)
            
            # Load and update label
            existing_data = self.s3.download_object(label_key)
            if not existing_data:
                logger.error(f"  ✗ Failed to load source label: {label_key}")
                return {"success": False, "files": []}
            
            label_json = json.loads(existing_data.decode("utf-8"))
            
            # Convert and merge annotations
            new_uiobjects = self.convert_cvat_shapes_to_uiobjects(
                shapes, image_width, image_height, cvat_label_mapping, ui_label_mapping
            )
            
            existing_uiobjects = label_json.get("uiobjects", [])
            merged_uiobjects = self.merge_uiobjects(existing_uiobjects, new_uiobjects)
            label_json["uiobjects"] = merged_uiobjects
            
            # Save to done
            json_bytes = json.dumps(label_json, indent=2).encode("utf-8")
            if self.s3.upload_object(done_label_key, json_bytes, skip_existing=False):
                copied_files.append(done_label_key)
                return {"success": True, "files": copied_files}
            else:
                logger.error(f"  ✗ Failed to save to done: {done_label_key}")
                return {"success": False, "files": []}
        
        except Exception as e:
            logger.error(f"  ✗ Error processing frame {frame_id} ({filename}): {e}")
            return {"success": False, "files": []}
    
    def _copy_image_file(
        self,
        source_key_base: str,
        done_key_base: str
    ) -> Optional[str]:
        """Copy image file with extension detection."""
        for ext in [".jpg", ".jpeg", ".png", ".bmp"]:
            source_key = source_key_base + ext
            if self.s3.check_file_exists(source_key):
                image_data = self.s3.download_object(source_key)
                if image_data:
                    done_key = done_key_base + ext
                    if self.s3.upload_object(done_key, image_data, skip_existing=False):
                        return done_key
                break
        
        return None
