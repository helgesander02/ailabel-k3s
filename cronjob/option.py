import argparse
from pathlib import Path
from typing import Any


def get_opts() -> Any:
    
    parser = argparse.ArgumentParser(
        description="CVAT Cronjob Controller - Automated task management"
    )
    
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be done without actually doing it"
    )
    
    parser.add_argument(
        "--cloud-storage",
        default="Seaweedfs_S3",
        help="Name of cloud storage in CVAT (default: Seaweedfs_S3)"
    )
    
    parser.add_argument(
        "--max-upload",
        type=int,
        default=20,
        help="Maximum number of uploads (Path A) (default: 20)"
    )
    
    parser.add_argument(
        "--max-import",
        type=int,
        default=20,
        help="Maximum number of imports (Path B) (default: 20)"
    )
    
    parser.add_argument(
        "--target-stage",
        default="acceptance",
        help="Target stage for export workflow (default: acceptance)"
    )
    
    parser.add_argument(
        "--target-state",
        default="completed",
        help="Target state for export workflow (default: completed)"
    )
    
    parser.add_argument(
        "--base-dir",
        type=Path,
        default=Path("data"),
        help="Base directory for output files (default: data)"
    )
    
    parser.add_argument(
        "--yaml-path",
        type=Path,
        default=Path("setting/ui_labelmap.yaml"),
        help="Path to label mapping YAML file (default: setting/ui_labelmap.yaml)"
    )
    
    return parser.parse_args()
