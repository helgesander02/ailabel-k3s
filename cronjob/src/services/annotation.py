import json
import logging
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from xml.dom import minidom

from PIL import Image

from ..managers.s3 import S3Manager
from .manifest import ImageAnnotation

logger = logging.getLogger(__name__)


class AnnotationService:
    """
    Service for processing and converting annotations.
    
    Handles loading annotations from S3, processing image metadata,
    and building CVAT-compatible XML annotation files.
    """
    
    def __init__(self, s3_manager: S3Manager) -> None:
        """
        Initialize annotation service.
        
        Args:
            s3_manager: S3Manager instance for file operations
        """
        self.s3 = s3_manager
    
    def load_json_from_s3(self, s3_key: str) -> Optional[Dict[str, Any]]:
        """
        Load and parse JSON file from S3.
        
        Args:
            s3_key: S3 object key
            
        Returns:
            Parsed JSON as dict, or None if failed
        """
        data = self.s3.download_object(s3_key)
        if not data:
            return None
        
        try:
            return json.loads(data.decode("utf-8"))
        except Exception as e:
            logger.error(f"Error parsing JSON from {s3_key}: {e}")
            return None
    
    def get_image_dimensions_from_s3(self, s3_key: str) -> Optional[Tuple[int, int]]:
        """
        Get image dimensions by downloading and reading from S3.
        
        Args:
            s3_key: S3 object key for the image
            
        Returns:
            Tuple of (width, height), or None if failed
        """
        image_data = self.s3.download_object(s3_key)
        if not image_data:
            return None
        
        try:
            with Image.open(BytesIO(image_data)) as img:
                return img.size
        except Exception as e:
            logger.error(f"Error reading image {s3_key}: {e}")
            return None
    
    def collect_label_files_from_s3(
        self,
        project_name: str,
        task_name: str
    ) -> Dict[str, List[str]]:
        """
        Collect all label files from S3 organized by dataset.
        
        Args:
            project_name: Project name
            task_name: Task name
            
        Returns:
            Dict mapping dataset names to lists of label file S3 keys
        """
        prefix = f"source/{project_name}/{task_name}/"
        logger.info(f"Scanning S3 for label files with prefix: {prefix}")
        
        # Get all label files
        label_keys = self.s3.list_objects(prefix, suffix=".json")
        
        # Organize by dataset
        datasets: Dict[str, List[str]] = {}
        for key in label_keys:
            # Parse: source/{project_name}/{task_name}/{dataset_name}/label/{filename}.json
            parts = key.replace(prefix, "").split("/")
            if len(parts) >= 3 and parts[1] == "label":
                dataset_name = parts[0]
                if dataset_name not in datasets:
                    datasets[dataset_name] = []
                datasets[dataset_name].append(key)
        
        logger.info(
            f"Found {len(datasets)} datasets with "
            f"{sum(len(v) for v in datasets.values())} label files"
        )
        return datasets
    
    def process_single_label_from_s3(
        self,
        project_name: str,
        task_name: str,
        dataset_name: str,
        label_s3_key: str,
        idx: int
    ) -> Optional[ImageAnnotation]:
        """
        Process a single label file from S3 into ImageAnnotation.
        
        Args:
            project_name: Project name
            task_name: Task name
            dataset_name: Dataset name
            label_s3_key: S3 key for the label JSON file
            idx: Image index in task
            
        Returns:
            ImageAnnotation object or None if processing failed
        """
        # Load label JSON
        data = self.load_json_from_s3(label_s3_key)
        if not data:
            return None
        
        filename = data.get("filename", Path(label_s3_key).stem)
        
        # Find corresponding image
        image_key = None
        found_ext = ".jpg"
        for ext in [".jpg", ".jpeg", ".png"]:
            potential_key = f"source/{project_name}/{task_name}/{dataset_name}/image/{filename}{ext}"
            if self.s3.check_file_exists(potential_key):
                image_key = potential_key
                found_ext = ext
                break
        
        if not image_key:
            logger.warning(f"Cannot find image for {filename} in dataset {dataset_name}")
            return None
        
        # Get image dimensions
        dimensions = self.get_image_dimensions_from_s3(image_key)
        if not dimensions:
            return None
        
        width, height = dimensions
        
        return ImageAnnotation(
            idx=idx,
            dataset_name=dataset_name,
            filename=filename,
            width=width,
            height=height,
            objects=data.get("uiobjects", []),
            extension=found_ext
        )
    
    def process_dataset_from_s3(
        self,
        project_name: str,
        task_name: str,
        dataset_name: str,
        label_keys: List[str],
        start_idx: int
    ) -> Tuple[List[ImageAnnotation], int]:
        """
        Process all labels in a dataset.
        
        Args:
            project_name: Project name
            task_name: Task name
            dataset_name: Dataset name
            label_keys: List of label file S3 keys
            start_idx: Starting index for images
            
        Returns:
            Tuple of (annotations, total_processed)
        """
        start_time = time.time()
        logger.debug(f"Processing dataset: {dataset_name}")
        
        annotations = []
        
        for i, label_key in enumerate(label_keys):
            annotation = self.process_single_label_from_s3(
                project_name, task_name, dataset_name, label_key, start_idx + i
            )
            if annotation:
                annotations.append(annotation)
        
        elapsed = time.time() - start_time
        logger.debug(
            f"Finished dataset {dataset_name}: {len(annotations)} images in {elapsed:.2f}s"
        )
        
        return annotations, len(label_keys)
    
    def process_all_datasets_from_s3(
        self,
        project_name: str,
        task_name: str,
        max_workers: int
    ) -> Tuple[List[ImageAnnotation], Set[int]]:
        """
        Process all datasets from S3 in parallel.
        
        Args:
            project_name: Project name
            task_name: Task name
            max_workers: Number of parallel workers
            
        Returns:
            Tuple of (all_annotations, class_ids)
        """
        start_time = time.time()
        
        # Collect all label files
        datasets = self.collect_label_files_from_s3(project_name, task_name)
        logger.info(f"Found {len(datasets)} datasets to process")
        
        all_annotations = []
        class_ids: Set[int] = set()
        
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {}
            current_idx = 0
            
            for dataset_name, label_keys in sorted(datasets.items()):
                future = executor.submit(
                    self.process_dataset_from_s3,
                    project_name, task_name, dataset_name, label_keys, current_idx
                )
                futures[future] = dataset_name
                current_idx += len(label_keys)
            
            for future in as_completed(futures):
                dataset_name = futures[future]
                try:
                    annotations, _ = future.result()
                    all_annotations.extend(annotations)
                    logger.info(f"Completed: {dataset_name} ({len(annotations)} images)")
                except Exception as e:
                    logger.error(f"Error processing {dataset_name}: {e}")
        
        # Collect all class IDs
        for annotation in all_annotations:
            for obj in annotation.objects:
                class_ids.add(obj.get("class_id", 0))
        
        # Sort by index
        all_annotations.sort(key=lambda x: x.idx)
        
        elapsed = time.time() - start_time
        logger.info(f"Total processing time: {elapsed:.2f}s")
        
        return all_annotations, class_ids
    
    def build_cvat_xml(
        self,
        annotations: List[ImageAnnotation],
        class_ids: Set[int],
        task_name: str,
        label_mapping: Dict[int, str]
    ) -> ET.Element:
        """
        Build CVAT XML structure from annotations.
        
        Args:
            annotations: List of image annotations
            class_ids: Set of all class IDs used
            task_name: Name for the task
            label_mapping: Mapping from class_id to label_name
            
        Returns:
            XML Element tree root
        """
        start_time = time.time()
        logger.debug("Building CVAT XML structure...")
        
        # Create root structure
        root = ET.Element("annotations")
        
        # Version
        version = ET.SubElement(root, "version")
        version.text = "1.1"
        
        # Meta section
        meta = ET.SubElement(root, "meta")
        task = ET.SubElement(meta, "task")
        
        task_id = ET.SubElement(task, "id")
        task_id.text = "1"
        
        task_name_elem = ET.SubElement(task, "name")
        task_name_elem.text = task_name
        
        task_size = ET.SubElement(task, "size")
        task_size.text = str(len(annotations))
        
        task_mode = ET.SubElement(task, "mode")
        task_mode.text = "annotation"
        
        # Labels
        labels_element = ET.SubElement(task, "labels")
        for class_id in sorted(class_ids):
            label = ET.SubElement(labels_element, "label")
            label_name = ET.SubElement(label, "name")
            label_name.text = label_mapping.get(class_id, f"class_{class_id}")
            ET.SubElement(label, "attributes")
        
        # Add images
        for annotation in annotations:
            self._create_image_element(root, annotation, label_mapping)
        
        elapsed = time.time() - start_time
        logger.debug(f"XML structure built in {elapsed:.2f}s")
        
        return root
    
    def _create_image_element(
        self,
        root: ET.Element,
        annotation: ImageAnnotation,
        label_mapping: Dict[int, str]
    ) -> ET.Element:
        """
        Create XML element for a single image.
        
        Args:
            root: XML root element
            annotation: Image annotation data
            label_mapping: Mapping from class_id to label_name
            
        Returns:
            Created image element
        """
        # Relative path (same as in manifest)
        xml_image_name = f"{annotation.dataset_name}/image/{annotation.filename}"
        
        image_elem = ET.SubElement(root, "image")
        image_elem.set("id", str(annotation.idx))
        image_elem.set("name", xml_image_name)
        image_elem.set("width", str(annotation.width))
        image_elem.set("height", str(annotation.height))
        
        # Add bounding boxes
        for obj in annotation.objects:
            bbox = obj.get("bbox", [])
            if len(bbox) != 4:
                continue
            
            x_min_norm, y_min_norm, x_max_norm, y_max_norm = bbox
            xtl = x_min_norm * annotation.width
            ytl = y_min_norm * annotation.height
            xbr = x_max_norm * annotation.width
            ybr = y_max_norm * annotation.height
            
            box = ET.SubElement(image_elem, "box")
            class_id = obj.get("class_id", 0)
            box.set("label", label_mapping.get(class_id, f"class_{class_id}"))
            box.set("xtl", f"{xtl:.2f}")
            box.set("ytl", f"{ytl:.2f}")
            box.set("xbr", f"{xbr:.2f}")
            box.set("ybr", f"{ybr:.2f}")
            box.set("occluded", "0")
            
            # Add optional attributes
            if obj.get("confidence") is not None:
                attr = ET.SubElement(box, "attribute")
                attr.set("name", "confidence")
                attr.text = str(obj["confidence"])
            
            if obj.get("track_id", -1) != -1:
                box.set("track_id", str(obj["track_id"]))
        
        return image_elem
    
    def xml_to_bytes(self, root: ET.Element) -> bytes:
        """
        Convert XML element tree to formatted bytes.
        
        Args:
            root: XML Element tree root
            
        Returns:
            Pretty-printed XML as UTF-8 encoded bytes
        """
        xml_str = minidom.parseString(ET.tostring(root, encoding="utf-8")).toprettyxml(indent="  ")
        return xml_str.encode("utf-8")
