import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


@dataclass
class ImageAnnotation:
    """
    Represents a single image with its annotations.
    
    Attributes:
        idx: Image index in the task (0-based)
        dataset_name: Name of the dataset directory
        filename: Image filename without extension
        width: Image width in pixels
        height: Image height in pixels
        objects: List of annotation objects with bbox and class info
        extension: Image file extension (e.g., ".jpg", ".png")
    """
    idx: int
    dataset_name: str
    filename: str
    width: int
    height: int
    objects: List[Dict[str, Any]] = field(default_factory=list)
    extension: str = ".jpg"
    
    def to_manifest_entry(self) -> Dict[str, Any]:
        """
        Convert to manifest entry format.
        
        Returns:
            Manifest entry dict with name, extension, width, height
        """
        return {
            "name": f"{self.dataset_name}/image/{self.filename}",
            "extension": self.extension,
            "width": self.width,
            "height": self.height
        }


class ManifestService:
    """
    Service for generating CVAT-compatible manifest files.
    
    Manifest files describe the structure of image datasets stored in
    cloud storage (S3) for CVAT to import them efficiently.
    """
    
    def create_manifest_entries(
        self,
        annotations: List[ImageAnnotation]
    ) -> List[Dict[str, Any]]:
        """
        Create manifest entries from image annotations.
        
        Args:
            annotations: List of image annotations to convert
            
        Returns:
            List of manifest entry dictionaries
        """
        return [annotation.to_manifest_entry() for annotation in annotations]
    
    def manifest_to_bytes(
        self,
        manifest_entries: List[Dict[str, Any]]
    ) -> bytes:
        """
        Convert manifest entries to CVAT manifest file format.
        
        CVAT manifest format is JSONL with header lines:
        1. {"version": "1.0"}
        2. {"type": "images"}
        3+ Individual image entries
        
        Args:
            manifest_entries: List of manifest entry dicts
            
        Returns:
            Manifest file content as UTF-8 encoded bytes
        """
        lines = [
            json.dumps({"version": "1.0"}),
            json.dumps({"type": "images"}),
            *[json.dumps(entry) for entry in manifest_entries]
        ]
        
        return "\n".join(lines).encode("utf-8") + b"\n"
