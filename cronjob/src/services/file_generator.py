import logging
import time
from pathlib import Path
from typing import Dict, Tuple

import yaml

from ..managers.s3 import S3Manager
from .annotation import AnnotationService
from .manifest import ManifestService

logger = logging.getLogger(__name__)


class SupportFileGenerator:
    """
    Generator for CVAT support files (manifest and annotations).
    
    Creates manifest.jsonl and ui_annotations.xml files from S3 data
    for CVAT task import.
    """
    
    def __init__(self, s3_manager: S3Manager) -> None:
        """
        Initialize file generator.
        
        Args:
            s3_manager: S3Manager instance for file operations
        """
        self.s3 = s3_manager
        self.annotation_service = AnnotationService(s3_manager)
        self.manifest_service = ManifestService()
    
    def load_label_mapping(self, yaml_path: Path) -> Dict[int, str]:
        """
        Load label mapping from YAML configuration file.
        
        Args:
            yaml_path: Path to YAML file with labels configuration
            
        Returns:
            Dict mapping class_id (int) to label_name (str)
            
        Example YAML format:
            labels:
              0: "Person"
              1: "Car"
        """
        with open(yaml_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
        
        return {int(k): v for k, v in config["labels"].items()}
    
    
    def process_and_save(
        self,
        project_name: str,
        task_name: str,
        cvat_task_name: str,
        label_mapping: Dict[int, str],
        output_dir: Path,
        max_workers: int = 4,
        upload_to_s3: bool = True,
        skip_existing: bool = True
    ) -> Tuple[Path, Path, bytes, bytes]:
        """
        Process S3 data and generate support files.
        
        Args:
            project_name: S3 project name
            task_name: S3 task name
            cvat_task_name: Name for the CVAT task
            label_mapping: Mapping from class_id to label_name
            output_dir: Local directory for output files
            max_workers: Number of parallel workers
            upload_to_s3: Whether to upload files to S3
            skip_existing: Skip if files already exist in S3
            
        Returns:
            Tuple of (xml_path, manifest_path, xml_data, manifest_data)
        """
        total_start_time = time.time()
        logger.info("=" * 60)
        logger.info("Processing CVAT files from S3")
        logger.info("=" * 60)
        logger.info(f"S3 Bucket: {self.s3.bucket_name}")
        logger.info(f"Project name: {project_name}")
        logger.info(f"Task name: {task_name}")
        logger.info(f"CVAT task name: {cvat_task_name}")
        logger.info("=" * 60)
        
        # Step 1: Process all datasets
        logger.info("Step 1/5: Scanning and processing S3 data...")
        annotations, class_ids = self.annotation_service.process_all_datasets_from_s3(
            project_name, task_name, max_workers
        )
        
        logger.info(f"Completed processing {len(annotations)} images")
        logger.info(f"Found {len(class_ids)} unique classes")
        
        # Step 2: Create manifest
        logger.info("Step 2/5: Creating manifest entries...")
        manifest_entries = self.manifest_service.create_manifest_entries(annotations)
        
        # Step 3: Build XML
        logger.info("Step 3/5: Building CVAT XML...")
        root = self.annotation_service.build_cvat_xml(
            annotations, class_ids, cvat_task_name, label_mapping
        )
        
        # Convert to bytes
        xml_data = self.annotation_service.xml_to_bytes(root)
        manifest_data = self.manifest_service.manifest_to_bytes(manifest_entries)
        
        # Step 4: Save locally
        logger.info("Step 4/5: Saving files locally...")
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        
        xml_path = output_dir / "ui_annotations.xml"
        manifest_path = output_dir / "manifest.jsonl"
        
        xml_path.write_bytes(xml_data)
        logger.info(f"  Saved ui_annotations.xml to: {xml_path}")
        
        manifest_path.write_bytes(manifest_data)
        logger.info(f"  Saved manifest.jsonl to: {manifest_path}")
        
        # Step 5: Upload to S3
        if upload_to_s3:
            logger.info("Step 5/5: Uploading files to S3...")
            
            xml_key = f"source/{project_name}/{task_name}/ui_annotations.xml"
            self.s3.upload_object(xml_key, xml_data, skip_existing)
            
            manifest_key = f"source/{project_name}/{task_name}/manifest.jsonl"
            self.s3.upload_object(manifest_key, manifest_data, skip_existing)
        else:
            logger.info("Step 5/5: Skipping S3 upload")
        
        # Summary
        total_elapsed = time.time() - total_start_time
        unique_datasets = len({a.dataset_name for a in annotations})
        
        logger.info("=" * 60)
        logger.info("Final summary")
        logger.info("=" * 60)
        logger.info(f"Processed {len(annotations)} images")
        logger.info(f"Found {unique_datasets} datasets")
        logger.info(f"Found {len(class_ids)} unique classes")
        logger.info(f"Total time: {total_elapsed:.2f}s")
        logger.info("=" * 60)
        logger.info("All files processed successfully!")
        
        return xml_path, manifest_path, xml_data, manifest_data
