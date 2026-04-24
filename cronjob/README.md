# CVAT Cronjob Controller

Automated controller for CVAT task management with S3 integration. Provides workflows for importing, exporting, and assigning tasks in CVAT.

## 📁 Project Structure

```
cronjob/
├── controller.py              # Main controller entry point (run this!)
├── option.py                  # Command-line argument definitions
├── setting/
│   └── ui_labelmap.yaml      # Label mapping configuration
├── src/
│   ├── cli/                  # Manual CLI commands
│   │   └── upload_manual.py # Manual upload script
│   ├── managers/             # API communication layer
│   │   ├── cvat.py          # CVAT API manager
│   │   └── s3.py            # S3 storage manager
│   ├── services/             # Core business logic
│   │   ├── annotation.py    # Annotation processing
│   │   ├── file_generator.py # Support file generation
│   │   └── manifest.py      # Manifest file handling
│   ├── utils/                # Utility functions
│   │   └── logger.py        # S3-enabled logging
│   └── workflows/            # High-level workflow orchestration
│       ├── import_workflows.py # Import workflow logic
│       ├── export.py        # Export workflow logic (TODO)
│       └── assignment.py    # Assignment workflow logic (TODO)
└── helm-chart/               # Kubernetes deployment
    └── templates/
        └── cronjob-import.yaml
```

### Directory Guidelines

- **`src/cli/`**: Manual commands for one-off operations
- **`src/managers/`**: Direct API communication with CVAT and S3 (use `CVATManager` and `S3Manager` everywhere)
- **`src/services/`**: Business logic for specific operations (annotations, manifests, etc.)
- **`src/utils/`**: Helper functions (logging, file I/O, etc.)
- **`src/workflows/`**: Complete workflows combining managers and services
- **`controller.py`**: Main entry point that calls workflows with parsed options
- **`option.py`**: All argparse definitions in one place

## 💻 Installation

### Prerequisites
* Python 3.12+ (recommended to use [uv](https://docs.astral.sh/uv/) for dependency management)

### Setup
1. Clone this repo:
   ```bash
   git clone {repo}
   cd ai-label/cronjob
   ```

2. Install uv (if not already installed):
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   # pip install uv
   ```

3. Create virtual environment and install dependencies:
   ```bash
   uv sync
   ```

4. Activate the virtual environment:
   ```bash
   source .venv/bin/activate  # macOS/Linux
   deactivate                 # exit env
   # .venv\Scripts\activate   # or on Windows:
   ```

5. Set up environment variables:
   * Copy the example environment file: `cp .env.example .env`
   * Open `.env` file and fill in the required information according to the comments

## 🚀 Usage

The controller provides three main workflows:

### 1. Import Workflow

Import tasks from S3 into CVAT with automatic file generation.

```bash
# Run import workflow
python controller.py import

# Dry run (show what would be done)
python controller.py import --dry-run

# Limit number of operations
python controller.py import --max-upload 10 --max-import 5

# Custom cloud storage
python controller.py import --cloud-storage "MyS3Storage"

# Custom paths
python controller.py import --base-dir ./data --yaml-path ./my_labels.yaml
```

**Import Options:**
- `--dry-run`: Show what would be done without executing
- `--cloud-storage`: Name of cloud storage in CVAT (default: `Seaweedfs_S3`)
- `--max-upload`: Maximum number of upload operations (default: `20`)
- `--max-import`: Maximum number of import operations (default: `20`)
- `--base-dir`: Base directory for output files (default: `../data`)
- `--yaml-path`: Path to label mapping YAML (default: `setting/ui_labelmap.yaml`)

### 2. Export Workflow (Coming Soon)

Export tasks from CVAT to S3.

```bash
# Run export workflow (not yet implemented)
python controller.py export --max-export 10 --format "CVAT 1.1"
```

### 3. Assignment Workflow (Coming Soon)

Assign tasks to users in CVAT.

```bash
# Run assignment workflow (not yet implemented)
python controller.py assignment --assignee username --max-assign 5
```

## 📝 Logging

All controller scripts automatically log their output and upload logs to S3 for better observability.

### Log Features
* **Console Output**: All logs are displayed in real-time on the console
* **S3 Upload**: Logs are automatically uploaded to `cvat/logs/` in your S3 bucket
* **Timestamped Filenames**: Logs are named with format `{workflow}_{YYYY-MM-DD_HH-MM-SS}.log`
  * Example: `import_2024-02-02_14-30-45.log`

### View Logs
Check your S3 bucket under `cvat/logs/` to view historical logs:
```
s3://your-bucket/cvat/logs/
├── import_2024-02-02_14-30-45.log
├── export_2024-02-02_15-20-30.log
└── assignment_2024-02-02_16-10-15.log
```

## 🔧 Development

### Adding a New Workflow

1. **Create workflow in `src/workflows/`**:
   ```python
   # src/workflows/my_workflow.py
   import logging
   from ..managers.s3 import S3Manager
   from ..managers.cvat import CVATManager
   
   logger = logging.getLogger(__name__)
   
   def my_workflow(param1, param2):
       logger.info("Starting my workflow...")
       s3 = S3Manager()
       cvat = CVATManager()
       # Your logic here
       return {"status": "success"}
   ```

2. **Add options in `option.py`**:
   ```python
   # Add to get_controller_opts()
   my_parser = subparsers.add_parser("my-workflow", help="My workflow")
   my_parser.add_argument("--param1", help="Parameter 1")
   ```

3. **Add handler in `controller.py`**:
   ```python
   from src.workflows.my_workflow import my_workflow
   
   def run_my_workflow(args, logger):
       result = my_workflow(args.param1, args.param2)
       return result
   
   # Add to main():
   elif args.command == "my-workflow":
       result = run_my_workflow(args, logger)
   ```

### Code Organization Principles

1. **Managers** (`src/managers/`): Only API communication, no business logic
2. **Services** (`src/services/`): Business logic, can use managers
3. **Workflows** (`src/workflows/`): Orchestration, uses both managers and services
4. **Controller** (`controller.py`): Entry point, minimal logic, just dispatch

## 🐳 Kubernetes Deployment

The controller can be deployed as a Kubernetes CronJob:

```bash
cd helm-chart
helm install cvat-cronjob . -f values.yaml
```

Configure the schedule in `values.yaml`:
```yaml
import:
  enabled: true
  schedule: "0 */6 * * *"  # Every 6 hours
```

## 📚 API Reference

### S3Manager
```python
from src.managers.s3 import S3Manager

s3 = S3Manager()
s3.upload_file(local_path, s3_key)
s3.download_file(s3_key, local_path)
s3.list_objects(prefix)
```

### CVATManager
```python
from src.managers.cvat import CVATManager

cvat = CVATManager()
cvat.create_task_with_cloud_storage(project_name, task_name, ...)
cvat.get_existing_tasks()
```

### Logger with S3
```python
from src.utils.logger import setup_logger_with_s3, finalize_logger
from src.managers.s3 import S3Manager

logger, s3_handler, log_filename = setup_logger_with_s3(
    name=__name__,
    log_prefix="my_workflow"
)

# Your code here
logger.info("Processing...")

# Upload logs at the end
s3 = S3Manager()
finalize_logger(s3_handler, s3, log_filename)
```

## 🐛 Troubleshooting

### Import fails with "Cloud storage not found"
Make sure the cloud storage name matches exactly in CVAT settings.

### Logs not uploading to S3
Check your S3 credentials in `.env` and verify the bucket exists.

### Tasks already exist in CVAT
The import workflow automatically skips tasks that already exist. Use `--dry-run` to see what would be imported.

## 📄 License

Internal use only - AITeam QA Development
