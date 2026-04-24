# K3S Deployment Guide - CVAT + SeaweedFS

> **Version**: 1.0  
> **Last Updated**: 2026-01-21  
> **Estimated Completion Time**: 2-3 hours

## 📋 Table of Contents

1. [Documentation Overview](#documentation-overview)
2. [Prerequisites Checklist](#prerequisites-checklist)
3. [System Architecture](#system-architecture)
4. [Environment Preparation](#environment-preparation)
5. [SeaweedFS Deployment](#seaweedfs-deployment)
6. [CVAT Deployment](#cvat-deployment)
7. [Integration Verification](#integration-verification)
8. [Troubleshooting](#troubleshooting)
9. [Next Steps](#next-steps)

---

## Documentation Overview

This document guides you through deploying a complete AI annotation infrastructure on a single-node K3s cluster, including:

- **SeaweedFS**: Distributed object storage system (S3-compatible interface)
- **CVAT**: Computer Vision Annotation Tool
- **PostgreSQL**: CVAT backend database
- **Kvrocks**: Redis-compatible cache layer
- **Traefik**: Unified Ingress controller

### Deployment Topology

```
┌─────────────────────────────────────────────────────────────┐
│  K3S Single Node (your-hostname)                            │
│                                                              │
│  ┌──────────────┐      ┌────────────────────────────────┐  │
│  │  SSD 1       │      │  SSD 2                          │  │
│  │  /mnt/ssd1   │      │  /mnt/ssd2                      │  │
│  │              │      │                                 │  │
│  │  - Master    │      │  - Volume Server (rack2)        │  │
│  │  - Filer     │      │  - Large Files & Images         │  │
│  │  - Volume    │      │                                 │  │
│  │    (rack1)   │      │                                 │  │
│  │  - PostgreSQL│      │                                 │  │
│  └──────────────┘      └────────────────────────────────┘  │
│                                                              │
│  ┌──────────────────────────────────────────────────────┐  │
│  │  Services Layer                                       │  │
│  │  - S3 Gateway (x2 replicas)                          │  │
│  │  - CVAT (Frontend + Backend + Workers)               │  │
│  │  - Traefik Ingress                                   │  │
│  └──────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────┘
```

## Architecture Diagram
![image](../../img/flow.png)

---

## Prerequisites Checklist

### Hardware Requirements

- [ ] **CPU**: Minimum 8 cores, recommended 16+ cores
- [ ] **Memory**: Minimum 32GB RAM, recommended 64GB+
- [ ] **Storage Configuration**:
  - [ ] SSD 1 (`/mnt/ssd1`): Minimum 500GB, recommended 1TB+
  - [ ] SSD 2 (`/mnt/ssd2`): Minimum 1TB, recommended 2TB+
  - [ ] Both SSDs properly mounted and writable
- [ ] **Network**: 
  - [ ] 1Gbps NIC (recommended 10Gbps)
  - [ ] Fixed internal IP address

### Software Requirements

**Required Software Versions**:
- K3s: v1.27+ 
- Kubectl: v1.27+
- Helm: v3.12+
- OS: Ubuntu 20.04+ / RHEL 8+ / Debian 11+

#### Installing K3s

If K3s is not yet installed, follow these steps:

```bash
# Install K3s (single-node mode)
curl -sfL https://get.k3s.io | sh -

# Wait for K3s to start
sudo systemctl status k3s

# Configure kubectl access (copy K3s kubeconfig to user directory)
mkdir -p ~/.kube
sudo cp /etc/rancher/k3s/k3s.yaml ~/.kube/config
sudo chown $USER:$USER ~/.kube/config
chmod 600 ~/.kube/config

# Or set environment variable
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
```

#### Verify Installation

```bash
# Check K3s version (requires v1.27+)
k3s --version
# Expected output: k3s version v1.27.x+k3s1

# Check kubectl
kubectl version --client
# Expected output: Client Version: v1.27.x

# Check Helm (requires v3.12+)
helm version
# Expected output: version.BuildInfo{Version:"v3.12.x", ...}

# Check node status (note your node hostname for later steps)
kubectl get nodes
# Expected output: Shows your node name (usually your machine hostname), status should be Ready

# Get node name and save as variable (for convenience)
export NODE_NAME=$(kubectl get nodes -o jsonpath='{.items[0].metadata.name}')
echo "Node name: $NODE_NAME"
```

#### Installing Helm

If Helm is not yet installed, follow these steps:

```bash
# Download and install Helm
curl https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash

# Verify Helm version (requires v3.12+)
helm version
# Expected output: version.BuildInfo{Version:"v3.12.x", ...}

# View added Helm repositories (optional)
helm repo list

# Add common Helm repositories (optional)
# helm repo add stable https://charts.helm.sh/stable
# helm repo add bitnami https://charts.bitnami.com/bitnami
# helm repo update
```

**Verify Helm Installation**:

```bash
# Check Helm can access Kubernetes cluster
helm list -A

# Expected output: Lists all installed Helm releases in all namespaces
# May return empty list if it's a new cluster
```

### Network Requirements

- [ ] **DNS Resolution** (modify `/etc/hosts` or use internal DNS):
  ```
  <NODE_IP>  cvat.local
  <NODE_IP>  s3.seaweedfs.local
  ```
- [ ] **Firewall Open Ports**:
  - `80/tcp`: HTTP (Traefik)
  - `443/tcp`: HTTPS (Traefik, if enabled)
  - `6443/tcp`: K3s API Server
  - `10250/tcp`: Kubelet metrics

### Permission Requirements

- [ ] Have `sudo` or `root` privileges
- [ ] K3s installed and running properly
- [ ] Current user can execute `kubectl` commands (usually requires KUBECONFIG configuration)

---

## System Architecture

### Separation of Concerns Design

This deployment uses a **dual-SSD separation of concerns** strategy to optimize performance and avoid I/O contention:

| Component | Storage Location | Responsibility | Rack Label |
|-----------|-----------------|----------------|------------|
| **SeaweedFS Master** | SSD1 | Metadata management | - |
| **SeaweedFS Filer** | SSD1 | Filesystem interface | - |
| **SeaweedFS Volume (rack1)** | SSD1 | Small files, metadata | rack1 |
| **SeaweedFS Volume (rack2)** | SSD2 | Large files, images | rack2 |
| **PostgreSQL** | SSD1 | CVAT database | - |
| **Kvrocks** | SSD1 | Redis cache | - |
| **CVAT Data** | SSD1 | Task data | - |

### Data Replication Strategy

SeaweedFS uses **`010` replication strategy**:

```
Format: [DataCenter][Rack][Node]
010 = 0 datacenter replicas + 1 rack replica + 0 node replicas
```

**Meaning**: 
- Data is automatically replicated between **rack1 (SSD1)** and **rack2 (SSD2)**
- Provides redundancy protection, failure of one SSD won't cause data loss
- Suitable for single-node dual-disk environments

### Service Dependencies

```
┌─────────────────────────────────────────┐
│  1. SeaweedFS Master (Startup: 1st)    │
│     └─> Cluster coordination & volume   │
└─────────────────────────────────────────┘
              ↓
┌─────────────────────────────────────────┐
│  2. SeaweedFS Volume Servers (2nd)      │
│     ├─> Volume SSD1 (rack1)             │
│     └─> Volume SSD2 (rack2)             │
└─────────────────────────────────────────┘
              ↓
┌─────────────────────────────────────────┐
│  3. SeaweedFS Filer (3rd)               │
│     └─> Filesystem abstraction layer    │
└─────────────────────────────────────────┘
              ↓
┌─────────────────────────────────────────┐
│  4. SeaweedFS S3 Gateway (4th)          │
│     └─> S3-compatible API               │
└─────────────────────────────────────────┘
              ↓
┌─────────────────────────────────────────┐
│  5. CVAT Stack (5th)                    │
│     ├─> PostgreSQL                      │
│     ├─> Kvrocks                         │
│     ├─> CVAT Backend                    │
│     └─> CVAT Frontend                   │
└─────────────────────────────────────────┘
```

---

## Environment Preparation

### 1. Check Disk Mounts

Before starting deployment, verify disks are properly mounted and available:

```bash
# Check disk mount status
df -h | grep -E '/mnt/ssd[12]'

# Expected output:
# /dev/nvme0n1p1  1.8T  115G  1.6T   7% /mnt/ssd1
# /dev/nvme1n1p1  3.5T  892G  2.5T  26% /mnt/ssd2
```

**Verify Disk Mounts**:

```bash
# Check if /mnt/ssd1 is mounted
if mountpoint -q /mnt/ssd1; then
    echo "✓ /mnt/ssd1 is mounted"
else
    echo "✗ /mnt/ssd1 is not mounted"
fi

# Check if /mnt/ssd2 is mounted
if mountpoint -q /mnt/ssd2; then
    echo "✓ /mnt/ssd2 is mounted"
else
    echo "✗ /mnt/ssd2 is not mounted"
fi
```

**Check Available Disk Space**:

```bash
# Check available space
df -h /mnt/ssd1 /mnt/ssd2

# Recommended minimum available space:
# - /mnt/ssd1: At least 300GB available
# - /mnt/ssd2: At least 800GB available
```

**Test Disk Writability**:

```bash
# Test write permissions
sudo touch /mnt/ssd1/test-write && sudo rm /mnt/ssd1/test-write
sudo touch /mnt/ssd2/test-write && sudo rm /mnt/ssd2/test-write

# If commands succeed, disks are writable
echo "✓ Disk write test passed"
```

**Common Mount Command Examples**:

If disks are not mounted, you can use the following commands to manually mount (adjust according to your situation):

```bash
# View available block devices
lsblk

# Expected output similar to:
# NAME        MAJ:MIN RM   SIZE RO TYPE MOUNTPOINT
# nvme0n1     259:0    0   1.8T  0 disk 
# └─nvme0n1p1 259:1    0   1.8T  0 part /mnt/ssd1
# nvme1n1     259:2    0   3.5T  0 disk 
# └─nvme1n1p1 259:3    0   3.5T  0 part /mnt/ssd2

# Manual mount example (if not mounted)
# sudo mkdir -p /mnt/ssd1
# sudo mkdir -p /mnt/ssd2
# sudo mount /dev/nvme0n1p1 /mnt/ssd1
# sudo mount /dev/nvme1n1p1 /mnt/ssd2

# Permanent mount (edit /etc/fstab)
# sudo nano /etc/fstab
# Add the following lines (adjust according to actual devices):
# /dev/nvme0n1p1  /mnt/ssd1  ext4  defaults  0  2
# /dev/nvme1n1p1  /mnt/ssd2  ext4  defaults  0  2
```

**Verify Filesystem Type**:

```bash
# View filesystem type
df -T /mnt/ssd1 /mnt/ssd2

# Expected output similar to:
# Filesystem     Type  1K-blocks      Used Available Use% Mounted on
# /dev/nvme0n1p1 ext4 1887436800 120586240 1670882560   7% /mnt/ssd1
# /dev/nvme1n1p1 ext4 3662109696 934559744 2541356032  26% /mnt/ssd2
```

### 2. Directory Structure Preparation

Create all required directories and set correct permissions:

```bash
# === SSD1 Directory Structure ===
sudo mkdir -p /mnt/ssd1/ai-label/seaweedfs/seaweed_data/{master,filer}
sudo mkdir -p /mnt/ssd1/seaweedfs

# === SSD2 Directory Structure ===
sudo mkdir -p /mnt/ssd2/seaweedfs

# === Set Permissions === (optional)
# SeaweedFS requires 1000:1000 (usually first non-root user)
sudo chown -R 1000:1000 /mnt/ssd1/ai-label/seaweedfs
sudo chown -R 1000:1000 /mnt/ssd1/seaweedfs
sudo chown -R 1000:1000 /mnt/ssd2/seaweedfs
```

### 3. Configure K3s Node Labels (Optional)

> **Note**: This deployment uses single-node configuration, Kubernetes will automatically schedule Pods to the only node. If you need more precise scheduling control, you can add custom labels:

```bash
# Optional: Add custom node labels (use actual node name)
# If NODE_NAME variable is set:
kubectl label node $NODE_NAME disk-type=ssd --overwrite
kubectl label node $NODE_NAME workload=ai-label --overwrite

# Verify labels (optional)
kubectl get nodes --show-labels
```

**You can skip this step in most cases**, the `nodeSelector` in the Helm Chart is already configured to select the correct node.

### 4. Create Namespace

```bash
# Create CVAT dedicated namespace
kubectl create namespace cvat

# Set as default namespace (optional, convenient for subsequent operations)
kubectl config set-context --current --namespace=cvat

# Verify
kubectl get namespace cvat
```

### 5. Prepare Helm Chart

```bash
# Enter project directory
cd /mnt/ssd1/ai-label/cvat/helm-chart

# Verify Helm Chart structure
helm lint .

# Expected output: ==> Linting .
#           1 chart(s) linted, 0 chart(s) failed
```

### 6. Disk Space Check

Confirm sufficient space before deployment:

```bash
# Check disk usage
df -h /mnt/ssd1 /mnt/ssd2

# At least:
# /mnt/ssd1: At least 300GB available space
# /mnt/ssd2: At least 800GB available space
```

---

## One-Time Complete Stack Deployment

### Architecture Overview

This deployment installs all the following components at once:

- **SeaweedFS**: Distributed object storage system (S3-compatible)
  - Master: Volume allocation and metadata management
  - Filer: POSIX filesystem interface
  - Volume Servers: Actual data storage (distributed across two SSDs)
  - S3 Gateway: AWS S3-compatible REST API
- **CVAT**: Computer Vision Annotation Tool
  - Frontend: Web UI
  - Backend Server: API server
  - Workers: Background task processing
  - PostgreSQL: CVAT backend database
  - Kvrocks: Redis-compatible cache layer

### 1. Configuration Check (Optional)

If you need to customize configuration, you can edit the Helm values file before deployment:

```bash
cd /Users/sanderhsu/Desktop/ai-label/cvat/helm-chart

# Backup original configuration (optional)
cp values.yaml values.yaml.backup
```

Confirm key configuration in `values.yaml`:

```yaml
seaweedfs:
  enabled: true
  
  image: chrislusf/seaweedfs:3.63
  imagePullPolicy: IfNotPresent
  
  # nodeSelector can specify node hostname (optional)
  # Single-node environment can omit, Kubernetes will schedule automatically
  nodeSelector:
    kubernetes.io/hostname: your-node-name
  
  s3:
    secret:
      create: true
      name: seaweedfs-s3-secret
      # Important: Change these credentials in production!
      accessKey: "any_key"
      secretKey: "any_secret"
    buckets:
      - cvat-data
      - cvat-images
      - cvat-models
```

> **Tip**: If your node hostname doesn't match the `nodeSelector` in `values.yaml`, please modify values.yaml or remove nodeSelector configuration (safe to remove in single-node environment).

**⚠️ Security Tip**: Use strong passwords in production!

```bash
# Generate secure access keys
ACCESS_KEY=$(openssl rand -base64 20)
SECRET_KEY=$(openssl rand -base64 40)

echo "ACCESS_KEY: $ACCESS_KEY"
echo "SECRET_KEY: $SECRET_KEY"

# Manually update accessKey and secretKey in values.yaml
```

### 2. Execute Deployment

Deploy all components at once using Helm:

```bash
# Enter Helm Chart directory
cd /Users/sanderhsu/Desktop/ai-label/cvat/helm-chart

# Deploy complete Stack
helm upgrade cvat . \
  --namespace cvat \
  --timeout 10m \
  --wait

# Wait for all Pods to be ready
kubectl get pods -n cvat -w
```

After deployment completes, you should see the following components running:

- **SeaweedFS**: Master, Filer, Volume Servers (x2), S3 Gateway (x2)
- **CVAT**: Frontend, Backend Server, Workers (import, export, annotation, etc.), PostgreSQL, Kvrocks

### 3. Verify Deployment Status

```bash
# Check all Pod status
kubectl get pods -n cvat

# Expected output:
# NAME                                                  READY   STATUS      RESTARTS   AGE
# cvat-backend-initializer-r14-9hqfl                    0/1     Completed   0          163m
# cvat-backend-server-744bb6fbb-x8ksn                   1/1     Running     0          2d3h
# cvat-backend-worker-annotation-76c8854844-jbzbv       1/1     Running     0          2d3h
# cvat-backend-worker-chunks-6bd8c5bb79-l5f4h           1/1     Running     0          2d3h
# cvat-backend-worker-chunks-6bd8c5bb79-tfjhh           1/1     Running     0          2d3h
# cvat-backend-worker-consensus-84c564d5b9-w6g8j        1/1     Running     0          2d3h
# cvat-backend-worker-export-5f84b774df-4xl5q           1/1     Running     0          2d3h
# cvat-backend-worker-export-5f84b774df-kr2zd           1/1     Running     0          2d3h
# cvat-backend-worker-import-579669c988-ftkvk           1/1     Running     0          2d3h
# cvat-backend-worker-import-579669c988-qhptc           1/1     Running     0          2d3h
# cvat-backend-worker-qualityreports-55df54bf64-jcxgs   1/1     Running     0          2d3h
# cvat-backend-worker-utils-6456cf4c4f-rdmcp            1/1     Running     0          2d3h
# cvat-backend-worker-webhooks-64c9797cd4-q95tv         1/1     Running     0          2d3h
# cvat-clickhouse-shard0-0                              1/1     Running     0          4d21h
# cvat-frontend-7bcdb596cd-kk6nl                        1/1     Running     0          4d21h
# cvat-grafana-84d5f8f9d5-hn49n                         1/1     Running     0          4d20h
# cvat-kvrocks-0                                        1/1     Running     0          4d21h
# cvat-opa-8fcc57497-tx8zj                              1/1     Running     0          4d21h
# cvat-postgresql-0                                     1/1     Running     0          4d21h
# cvat-redis-master-0                                   1/1     Running     0          4d21h
# cvat-seaweed-filer-0                                  1/1     Running     0          168m
# cvat-seaweed-master-0                                 1/1     Running     0          172m
# cvat-seaweed-s3-587b49d9f8-6fv6x                      1/1     Running     0          174m
# cvat-seaweed-s3-587b49d9f8-jpqhq                      1/1     Running     0          174m
# cvat-seaweed-vol-ssd1-697dc76f7f-47jm2                1/1     Running     0          163m
# cvat-seaweed-vol-ssd2-6976dfc997-khgdq                1/1     Running     0          163m
# cvat-vector-0                                         1/1     Running     0          4d20h

# Check Services
kubectl get svc -n cvat

# Expected output:
# NAME                       TYPE        CLUSTER-IP      EXTERNAL-IP   PORT(S)                                        AGE
# cvat-backend-service       ClusterIP   10.43.35.130    <none>        8080/TCP                                       4d21h
# cvat-clickhouse            ClusterIP   10.43.34.66     <none>        8123/TCP,9000/TCP,9004/TCP,9005/TCP,9009/TCP   4d21h
# cvat-clickhouse-headless   ClusterIP   None            <none>        8123/TCP,9000/TCP,9004/TCP,9005/TCP,9009/TCP   4d21h
# cvat-frontend-service      ClusterIP   10.43.203.186   <none>        8000/TCP                                       4d21h
# cvat-grafana               ClusterIP   10.43.208.208   <none>        80/TCP                                         4d21h
# cvat-kvrocks               ClusterIP   10.43.87.3      <none>        6666/TCP                                       4d21h
# cvat-postgresql            ClusterIP   10.43.191.68    <none>        5432/TCP                                       4d21h
# cvat-postgresql-hl         ClusterIP   None            <none>        5432/TCP                                       4d21h
# cvat-redis-headless        ClusterIP   None            <none>        6379/TCP                                       4d21h
# cvat-redis-master          ClusterIP   10.43.44.58     <none>        6379/TCP                                       4d21h
# cvat-seaweed-filer         ClusterIP   10.43.235.218   <none>        8888/TCP,18888/TCP                             3h11m
# cvat-seaweed-master        ClusterIP   10.43.155.232   <none>        9333/TCP,19333/TCP                             3h11m
# cvat-vector                ClusterIP   10.43.47.8      <none>        8282/TCP                                       4d21h
# cvat-vector-headless       ClusterIP   None            <none>        8282/TCP                                       4d21h
# opa                        ClusterIP   10.43.243.189   <none>        8181/TCP                                       4d21h
# seaweed-s3-service         ClusterIP   10.43.19.203    <none>        80/TCP                                         3h11m

# Check Ingress
kubectl get ingress -n cvat

# Expected output:
# NAME                   CLASS     HOSTS                ADDRESS       PORTS   AGE
# cvat                   traefik   cvat.local           10.58.2.135   80      4d20h
# cvat-analytics         traefik   cvat.local           10.58.2.135   80      4d20h
# cvat-seaweed-ingress   traefik   s3.seaweedfs.local   10.58.2.135   80      3h12m
```

### 4. Create CVAT Superuser

First-time CVAT usage requires creating an admin account:

```bash
# Enter CVAT backend Pod
kubectl exec -it -n cvat \
  $(kubectl get pod -n cvat -l component=server -o jsonpath='{.items[0].metadata.name}') \
  -- bash

# Create superuser inside Pod
python manage.py createsuperuser

# Follow prompts to enter:
# Username: admin
# Email address: admin@cvat.local
# Password: (enter your password)
# Password (again): (enter again)

# Success message: Superuser created successfully.

# Exit Pod
exit
```

### 5. Configure Local DNS Resolution

```bash
# Get node IP
NODE_IP=$(kubectl get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')

# Add to /etc/hosts
echo "$NODE_IP cvat.local" | sudo tee -a /etc/hosts
echo "$NODE_IP s3.seaweedfs.local" | sudo tee -a /etc/hosts

# Verify resolution
ping -c 2 cvat.local
```

### 6. Access CVAT Web UI

**First Login**:

1. Browser access: `http://cvat.local`
2. Login with the superuser credentials you just created:
   - Username: `admin`
   - Password: `admin`

**Forgot Password? Reset Password**:
```bash
kubectl exec -it -n cvat \
  $(kubectl get pod -n cvat -l component=server -o jsonpath='{.items[0].metadata.name}') \
  -- python manage.py changepassword admin
```

**Cloud Storages**:
1. Click the + button in the upper right corner of Cloud Storages
2. Fill in the information
   - Display name: {type_your_name}
   - Provider: `Amazon S3`
      - Bucket name: {type_your_bucket_name}
      - Authentication type: `Key id and secret access key pair` 
         - Access Key ID: {type_your_s3_accessKey}
         - Secret access key: {type_your_s3_secretKey}
      - Endpoint URL: `http://seaweed-s3-service.cvat.svc.cluster.local`

---

## SeaweedFS Verification and Testing

Now that all components are deployed, let's verify that SeaweedFS components are working properly.

### 1. Verify SeaweedFS Master

**Check Master Service**:

```bash
# Monitor Master Pod status
kubectl get pods -n cvat -l component=master

# Expected output (status should be Running):
# NAME                                READY   STATUS    RESTARTS   AGE
# cvat-seaweedfs-seaweed-master-0     1/1     Running   0          5m

# Check Master logs
kubectl logs -n cvat -l component=master --tail=50

# Expected: [master] accepting connections on port 9333
```

**Check Volume Servers**:

```bash
# Check Volume Server status
kubectl get pods -n cvat -l component=volume

# Expected output:
# NAME                                    READY   STATUS    RESTARTS   AGE
# cvat-seaweedfs-seaweed-vol-ssd1-xxx     1/1     Running   0          5m
# cvat-seaweedfs-seaweed-vol-ssd2-xxx     1/1     Running   0          5m
```

**Verify Volume Registration**:

```bash
# Enter Master Pod to view registered Volume Servers
kubectl exec -n cvat -it \
  $(kubectl get pod -n cvat -l component=master -o jsonpath='{.items[0].metadata.name}') \
  -- /usr/bin/weed shell << 'EOF'
volume.list
exit
EOF

# Expected output should show two Volume Servers:
# DataCenter dc1
#   Rack rack1
#     - Volume Server at <IP>:8081 (ssd1)
#   Rack rack2
#     - Volume Server at <IP>:8082 (ssd2)
```

**Check Filer**:

```bash
# Check Filer status
kubectl get pods -n cvat -l component=filer

# Expected output:
# NAME                                READY   STATUS    RESTARTS   AGE
# cvat-seaweedfs-seaweed-filer-0      1/1     Running   0          5m

# Check Filer logs
kubectl logs -n cvat -l component=filer --tail=30

# Expected: [filer] start with master: cvat-seaweedfs-seaweed-master:9333
```

**Check S3 Gateway**:

```bash
# S3 Gateway (2 replicas for high availability)
kubectl get pods -n cvat -l component=s3

# Expected output:
# NAME                              READY   STATUS    RESTARTS   AGE
# cvat-seaweedfs-seaweed-s3-xxx     1/1     Running   0          5m
# cvat-seaweedfs-seaweed-s3-yyy     1/1     Running   0          5m

# Check S3 Service
kubectl get svc -n cvat seaweed-s3-service

# Expected output:
# NAME                  TYPE        CLUSTER-IP      EXTERNAL-IP   PORT(S)   AGE
# seaweed-s3-service    ClusterIP   10.43.xxx.xxx   <none>        80/TCP    5m
```

### 2. Create S3 Buckets

Create S3 buckets required by CVAT:

```bash
# Get S3 credentials (extract from Secret)
S3_ACCESS_KEY=$(kubectl get secret -n cvat seaweedfs-s3-secret -o jsonpath='{.data.accessKey}' | base64 -d)
S3_SECRET_KEY=$(kubectl get secret -n cvat seaweedfs-s3-secret -o jsonpath='{.data.secretKey}' | base64 -d)

echo "Access Key: $S3_ACCESS_KEY"
echo "Secret Key: $S3_SECRET_KEY"

# Create buckets using AWS CLI (requires aws-cli installation)
# If aws-cli is not installed, you can skip this step, SeaweedFS will auto-create buckets

# Method 1: Using AWS CLI (if installed)
aws configure set aws_access_key_id "$S3_ACCESS_KEY"
aws configure set aws_secret_access_key "$S3_SECRET_KEY"
aws configure set region us-east-1

# Create buckets (via kubectl port-forward)
kubectl port-forward -n cvat svc/seaweed-s3-service 8333:80 &
PORT_FORWARD_PID=$!

sleep 3

aws --endpoint-url http://localhost:8333 s3 mb s3://cvat-data
aws --endpoint-url http://localhost:8333 s3 mb s3://cvat-images
aws --endpoint-url http://localhost:8333 s3 mb s3://cvat-models

# List all buckets for verification
aws --endpoint-url http://localhost:8333 s3 ls

# Close port-forward
kill $PORT_FORWARD_PID

# Method 2: Using curl (if no AWS CLI)
kubectl run s3-bucket-creator --image=curlimages/curl:latest --rm -it --restart=Never -n cvat -- sh -c "
curl -X PUT http://seaweed-s3-service/cvat-data
curl -X PUT http://seaweed-s3-service/cvat-images
curl -X PUT http://seaweed-s3-service/cvat-models
"
```

### 3. Configure Ingress

SeaweedFS S3 Gateway Ingress is already configured in the Helm Chart:

```bash
# Check SeaweedFS Ingress
kubectl get ingress -n cvat | grep seaweed

# Expected output:
# cvat-seaweedfs-s3-ingress   traefik   s3.seaweedfs.local   ...

# Test Ingress (from node localhost)
curl -I http://s3.seaweedfs.local

# Expected: HTTP 200 or 403 (depending on authentication configuration)
```

**Configure Local DNS Resolution**:

```bash
# Get node IP
NODE_IP=$(kubectl get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')

# Add to /etc/hosts (requires sudo)
echo "$NODE_IP s3.seaweedfs.local" | sudo tee -a /etc/hosts

# Verify resolution
ping -c 2 s3.seaweedfs.local
```

### 4. SeaweedFS Verification Test

Run complete functional tests:

```bash
# === Test 1: Upload file to S3 ===
kubectl port-forward -n cvat svc/seaweed-s3-service 8333:80 &
PORT_FORWARD_PID=$!
sleep 3

# Create test file
echo "Hello SeaweedFS from K3s!" > /tmp/test-file.txt

# Upload using curl (S3 PUT Object)
curl -X PUT \
  --data-binary @/tmp/test-file.txt \
  -H "x-amz-date: $(date -u +%Y%m%dT%H%M%SZ)" \
  http://localhost:8333/cvat-data/test-file.txt

# === Test 2: Download file ===
curl http://localhost:8333/cvat-data/test-file.txt

# Expected output: Hello SeaweedFS from K3s!

# === Test 3: List bucket contents ===
curl http://localhost:8333/cvat-data/

# Expected: XML format file list

# Cleanup
kill $PORT_FORWARD_PID
rm /tmp/test-file.txt
```

**Performance Benchmark Test** (Optional):

```bash
# Using s3-benchmark tool (requires installation)
# Or use dd + curl for simple test

# Write speed test (upload 100MB file)
dd if=/dev/zero of=/tmp/test-100mb.bin bs=1M count=100

time curl -X PUT \
  --data-binary @/tmp/test-100mb.bin \
  http://localhost:8333/cvat-data/benchmark-test.bin

# Record time, calculate speed (MB/s = 100 / time(seconds))

rm /tmp/test-100mb.bin
```

### Common Issues Troubleshooting

#### Issue 1: Master Pod Cannot Start

```bash
# Check Pod events
kubectl describe pod -n cvat -l component=master

# Common causes:
# 1. Directory doesn't exist or permission error
sudo ls -la /mnt/ssd1/ai-label/seaweedfs/seaweed_data/master
sudo chown -R 1000:1000 /mnt/ssd1/ai-label/seaweedfs

# 2. Port conflict
sudo netstat -tlnp | grep 9333

# 3. Node selector mismatch
kubectl get nodes --show-labels
```

#### Issue 2: Volume Server Not Registered to Master

```bash
# Check Volume Server logs
kubectl logs -n cvat -l component=volume,disk=ssd1

# Check network connection
kubectl exec -n cvat \
  $(kubectl get pod -n cvat -l component=volume,disk=ssd1 -o jsonpath='{.items[0].metadata.name}') \
  -- nc -zv cvat-seaweedfs-seaweed-master 9333

# Expected: Connection to cvat-seaweedfs-seaweed-master 9333 port [tcp/*] succeeded!
```

#### Issue 3: S3 Gateway Returns 500 Error

```bash
# Check if Filer is normal
kubectl get pods -n cvat -l component=filer

# Check S3 Gateway logs
kubectl logs -n cvat -l component=s3 --tail=100

# Common cause: Filer connection failed
# Solution: Restart S3 Gateway Pods
kubectl rollout restart deployment -n cvat -l component=s3
```

---

## CVAT Functional Verification

After deployment is complete, let's test CVAT's complete workflow using automated scripts.

This verification process uses three Python scripts to automate data import, upload, and task creation:

- `script/process.py`: Process raw data and generate CVAT-compatible XML and manifest
- `script/upload_s3.py`: Upload data to SeaweedFS S3
- `script/import.py`: Automatically create CVAT tasks and import pre-annotations

### Prerequisites

#### 1. Data Directory Structure

Prepare your data following this directory structure:

```
data/2D-Print-Album/          # Base data directory
├── subdirectory-1/            # Sub-dataset directory
│   ├── image/                 # Image files
│   │   ├── image001.jpg
│   │   ├── image002.jpg
│   │   └── ...
│   └── label/                 # Annotation files (JSON format)
│       ├── image001.json
│       ├── image002.json
│       └── ...
├── subdirectory-2/
│   ├── image/
│   └── label/
└── ...
```

**Annotation JSON Format Example**:

```json
{
  "filename": "image001",
  "uiobjects": [
    {
      "class_id": 0,
      "bbox": [0.1, 0.2, 0.8, 0.9],
      "confidence": 0.95,
      "track_id": 1
    }
  ]
}
```

- `bbox`: Normalized coordinates `[x_min, y_min, x_max, y_max]` (values range 0-1)
- `class_id`: Class ID (needs to be defined in `setting/ui_labelmap.yaml`)

#### 2. Configure Label Mapping

Create or edit `setting/ui_labelmap.yaml` to define class ID to label name mapping:

```yaml
labels:
  0: Person
  2: Pet
  3: Animal
  6: Car
  8: Truck
  11: Van
  12: Suv
```

#### 3. Configure Environment Variables

Create `.env` file and configure required environment variables:

```bash
# SeaweedFS S3 configuration
S3_ENDPOINT=http://s3.seaweedfs.local
ACCESS_KEY=any_key
SECRET_KEY=any_secret
BUCKET_NAME=cvat-data

# CVAT configuration
CVAT_HOST=http://cvat.local
CVAT_USERNAME=admin
CVAT_PASSWORD=your_password
```

> **Note**: Please replace `ACCESS_KEY`, `SECRET_KEY`, and `CVAT_PASSWORD` with actual credentials. S3 credentials can be retrieved from Kubernetes Secret:

```bash
# Get S3 credentials
kubectl get secret -n cvat seaweedfs-s3-secret -o jsonpath='{.data.accessKey}' | base64 -d
kubectl get secret -n cvat seaweedfs-s3-secret -o jsonpath='{.data.secretKey}' | base64 -d
```

### Step 1: Manually Create Project in CVAT Web UI

Before running scripts, you need to manually create a project in CVAT Web UI:

1. Browser access: `http://cvat.local`
2. Login with admin account (e.g., `admin` / `your_password`)
3. Click **Projects** → **Create new project**
4. Fill in project information:
   - **Name**: `PII` (or your custom project name)
   - **Labels**: Add labels that must match labels defined in `setting/ui_labelmap.yaml`
     - For example: `person`, `car`, `bicycle`, `dog`
5. Click **Submit** to create project

> **Important**: Project name and labels must be created before running scripts. Scripts will find project ID by project name.

### Step 2: Process Data Using process.py

The `script/process.py` script will:
- Read images and JSON annotation files from multiple subdirectories
- Convert JSON annotations to CVAT-compatible XML format (CVAT 1.1 format)
- Generate `manifest.jsonl` file for CVAT use
- Use multi-threading for parallel processing to improve speed

**Execute Command**:

```bash
# Ensure in project root directory
cd /Users/sanderhsu/Desktop/ai-label

# Install dependencies (if not already installed)
pip install Pillow python-dotenv pyyaml

# Execute data processing script
python script/process.py
```

**Script Parameter Description** (configured in script `__main__` section):

```python
base_path = Path("data/2D-Print-Album")      # Data base directory
xml_path = base_path / "ui_annotations.xml"  # Output XML path
manifest_path = base_path / "manifest.jsonl" # Output manifest path
task_name = "ui_album"                       # Task name
bucket_name = "test-bucket"                  # S3 bucket name
prefix = "2D-Print-Album"                    # S3 prefix (corresponds to data directory)
workers = 4                                  # Number of parallel worker threads
```

**Expected Output**:

```
2026-01-21 14:30:00 - INFO - Processing data/2D-Print-Album
2026-01-21 14:30:05 - INFO - Completed processing 1250 images
2026-01-21 14:30:06 - INFO - ✓ Successfully generated CVAT XML: data/2D-Print-Album/ui_annotations.xml
2026-01-21 14:30:06 - INFO - ✓ Successfully generated manifest: data/2D-Print-Album/manifest.jsonl
2026-01-21 14:30:06 - INFO - Total processing time: 6.23 seconds
```

**Generated Files**:

- `data/2D-Print-Album/ui_annotations.xml`: CVAT-compatible annotation file
- `data/2D-Print-Album/manifest.jsonl`: Image metadata file

### Step 3: Upload Data to S3 Using upload_s3.py

The `script/upload_s3.py` script will:
- Upload processed images, annotations, and manifest to SeaweedFS S3
- Use multi-threading for parallel upload to greatly improve upload speed
- Support resume from breakpoint (skip existing files)
- Verify data integrity after upload completes

**Execute Command**:

```bash
# Ensure .env file is properly configured
# Execute upload script
python script/upload_s3.py
```

**Script Parameter Description** (configured in script `__main__` section):

```python
base_path = Path("data/2D-Print-Album")  # Local data directory
s3_prefix = "2D-Print-Album"             # S3 storage path prefix
max_workers = 20                         # Number of parallel upload threads (adjust based on network conditions)
skip_existing = True                     # Whether to skip existing files
```

**Expected Output**:

```
2026-01-21 14:35:00 - INFO - ============================================================
2026-01-21 14:35:00 - INFO - Starting to upload to SeaweedFS
2026-01-21 14:35:00 - INFO - ============================================================
2026-01-21 14:35:00 - INFO - Local path: data/2D-Print-Album
2026-01-21 14:35:00 - INFO - S3 Bucket: cvat-data
2026-01-21 14:35:00 - INFO - S3 prefix: 2D-Print-Album
2026-01-21 14:35:00 - INFO - Max workers: 20
2026-01-21 14:35:00 - INFO - Skip existing: True
2026-01-21 14:35:00 - INFO - ============================================================
2026-01-21 14:35:01 - INFO - Scanning files...
2026-01-21 14:35:02 - INFO - Found 2501 files to process:
2026-01-21 14:35:02 - INFO -   - Images: 1250
2026-01-21 14:35:02 - INFO -   - Labels: 1250
2026-01-21 14:35:02 - INFO -   - Metadata: 1
2026-01-21 14:35:02 - INFO - ============================================================
2026-01-21 14:35:02 - INFO - Step 1/4: Upload metadata files
2026-01-21 14:35:03 - INFO - Completed upload of metadata:
2026-01-21 14:35:03 - INFO -   Total: 1
2026-01-21 14:35:03 - INFO -   Success: 1
2026-01-21 14:35:03 - INFO -   Skipped: 0
2026-01-21 14:35:03 - INFO -   Failed: 0
2026-01-21 14:35:03 - INFO -   Time: 0.85s
2026-01-21 14:35:03 - INFO - Step 2/4: Upload images
2026-01-21 14:35:45 - INFO - Completed upload of image:
2026-01-21 14:35:45 - INFO -   Total: 1250
2026-01-21 14:35:45 - INFO -   Success: 1250
2026-01-21 14:35:45 - INFO -   Skipped: 0
2026-01-21 14:35:45 - INFO -   Failed: 0
2026-01-21 14:35:45 - INFO -   Time: 42.15s
2026-01-21 14:35:45 - INFO - Step 3/4: Upload labels
2026-01-21 14:35:58 - INFO - Completed upload of label:
2026-01-21 14:35:58 - INFO -   Total: 1250
2026-01-21 14:35:58 - INFO -   Success: 1250
2026-01-21 14:35:58 - INFO -   Skipped: 0
2026-01-21 14:35:58 - INFO -   Failed: 0
2026-01-21 14:35:58 - INFO -   Time: 13.27s
2026-01-21 14:35:58 - INFO - Step 4/4: Verify uploads
2026-01-21 14:36:02 - INFO - ✅ Verification passed! All sampled files were correctly uploaded
2026-01-21 14:36:02 - INFO - ============================================================
2026-01-21 14:36:02 - INFO - 📊 Final summary
2026-01-21 14:36:02 - INFO - ============================================================
2026-01-21 14:36:02 - INFO - 📸 Images:    Success 1250, Skipped 0, Failed 0
2026-01-21 14:36:02 - INFO - 📋 Labels:    Success 1250, Skipped 0, Failed 0
2026-01-21 14:36:02 - INFO - 📄 Metadata:  Success 1, Skipped 0, Failed 0
2026-01-21 14:36:02 - INFO - ⏱️  Total time: 59.67s (0.99 minutes)
2026-01-21 14:36:02 - INFO - 📈 Average speed: 41.93 files/second
2026-01-21 14:36:02 - INFO - ============================================================
2026-01-21 14:36:02 - INFO - ✅ All files uploaded successfully!
```

**Upload Content**:

- **Image files**: `2D-Print-Album/subdirectory-*/image/*.jpg`
- **Annotation files**: `2D-Print-Album/subdirectory-*/label/*.json`
- **Manifest**: `2D-Print-Album/manifest.jsonl`

### Step 4: Configure Cloud Storage (First Time Only)

Before executing `import.py`, you need to configure Cloud Storage connection in CVAT:

1. Login to CVAT Web UI: `http://cvat.local`
2. Click user avatar in upper right → **Cloud storages**
3. Click **+** to create new Cloud Storage
4. Fill in configuration:
   - **Display name**: `Seaweedfs_S3` (or your custom name, must match `cloud_storage_name` in script)
   - **Provider**: Select `AWS S3`
   - **Bucket name**: `cvat-data` (matches `BUCKET_NAME` in `.env`)
   - **Authentication type**: Select `Key id and secret key pair`
   - **Access key ID**: Enter your S3 `ACCESS_KEY`
   - **Secret access key**: Enter your S3 `SECRET_KEY`
   - **Endpoint URL**: `http://seaweed-s3-service:80` (K8s internal service address)
   - **Region**: `us-east-1` (or keep default)
   - **Prefix**: Leave empty (or set according to needs)
5. Click **Submit** to save

> **Note**: Cloud Storage configuration only needs to be set once, subsequent tasks can reuse it.

### Step 5: Automatically Create Task Using import.py

The `script/import.py` script will:
- Connect to CVAT API
- Find specified project (by project name)
- Find configured Cloud Storage (by storage name)
- Create new task and associate with project
- Attach data from Cloud Storage (using manifest.jsonl)
- Wait for CVAT to process images
- Import pre-annotations (using ui_annotations.xml)

**Execute Command**:

```bash
# Ensure .env file is properly configured
# Install dependencies (if not already installed)
pip install cvat-sdk python-dotenv

# Execute task import script
python script/import.py
```

**Script Parameter Description** (configured in script `__main__` section):

```python
project_name = "PII"                                    # CVAT project name (must exist)
task_name = "2D-Print-Album"                           # New task name
cloud_storage_name = "Seaweedfs_S3"                    # Cloud Storage name (must be configured)
manifest_name = "manifest.jsonl"                       # Manifest filename
manifest_prefix = "2D-Print-Album"                     # Manifest path prefix in S3
annotation_file = Path("data/2D-Print-Album/ui_annotations.xml")  # Local pre-annotation file path
image_quality = 50                                     # Image quality (1-100, affects transfer speed)
max_wait = 2000                                        # Maximum time to wait for task processing (seconds)
```

**Expected Output**:

```
2026-01-21 14:40:00 - INFO - ✓ CVAT config loaded
2026-01-21 14:40:00 - INFO -   - Host: http://cvat.local
2026-01-21 14:40:00 - INFO -   - Username: admin
2026-01-21 14:40:00 - INFO - 
2026-01-21 14:40:00 - INFO - ============================================================
2026-01-21 14:40:00 - INFO - Creating CVAT Task from Cloud Storage
2026-01-21 14:40:00 - INFO - ============================================================
2026-01-21 14:40:01 - INFO - ✓ Connected to CVAT
2026-01-21 14:40:01 - INFO - Step 1: Looking for project 'PII'
2026-01-21 14:40:01 - INFO -   ✓ Found project (ID: 3)
2026-01-21 14:40:01 - INFO - Step 2: Looking for cloud storage 'Seaweedfs_S3'
2026-01-21 14:40:02 - INFO -   ✓ Found cloud storage (ID: 1)
2026-01-21 14:40:02 - INFO - Step 3: Creating task '2D-Print-Album'
2026-01-21 14:40:03 - INFO -   ✓ Task created (ID: 15)
2026-01-21 14:40:03 - INFO - Step 4: Attaching data from cloud storage
2026-01-21 14:40:03 - INFO -   Using manifest: 2D-Print-Album/manifest.jsonl
2026-01-21 14:40:04 - INFO -   ✓ Data attachment request sent
2026-01-21 14:40:04 - INFO - Step 5: Waiting for CVAT to process images...
2026-01-21 14:41:20 - INFO -   ✓ Status: Finished
2026-01-21 14:41:21 - INFO -   ✓ Task ready with 1250 images
2026-01-21 14:41:21 - INFO - Step 6: Importing pre-annotations...
2026-01-21 14:41:35 - INFO -   ✓ Pre-annotations imported successfully
2026-01-21 14:41:35 - INFO -   File: data/2D-Print-Album/ui_annotations.xml
2026-01-21 14:41:35 - INFO - ============================================================
2026-01-21 14:41:35 - INFO - ✨ Completed!
2026-01-21 14:41:35 - INFO - ============================================================
2026-01-21 14:41:35 - INFO - Task ID: 15
2026-01-21 14:41:35 - INFO - Task name: 2D-Print-Album
2026-01-21 14:41:35 - INFO - CVAT URL: http://cvat.local/tasks/15
2026-01-21 14:41:35 - INFO - Project URL: http://cvat.local/projects/3
2026-01-21 14:41:35 - INFO - ============================================================
2026-01-21 14:41:35 - INFO - 
2026-01-21 14:41:35 - INFO - 📊 Result Summary:
2026-01-21 14:41:35 - INFO -   Task ID: 15
2026-01-21 14:41:35 - INFO -   Images: 1250
2026-01-21 14:41:35 - INFO -   Annotations imported: ✓
```

**Script Function Details**:

1. **Connect CVAT**: Use CVAT SDK to connect to CVAT server and authenticate credentials
2. **Find Project**: Find project ID by project name
3. **Find Cloud Storage**: Find storage ID by storage name
4. **Create Task**: Create new task under specified project
5. **Attach Data**: Attach data from Cloud Storage (use manifest.jsonl to specify image list)
6. **Wait for Processing**: Poll task status, wait for CVAT to finish processing images (generate thumbnails, build indexes, etc.)
7. **Import Pre-annotations**: Upload XML annotation file, import pre-annotations into task

### Verify Results

#### 1. Check Task in CVAT Web UI

1. Browser access: `http://cvat.local/tasks/<task_id>`
   - For example: `http://cvat.local/tasks/15`
2. Check task status:
   - **Status**: Should show `Completed` or `Finished`
   - **Total frames**: Should show correct image count (e.g., 1250)
3. Click **Open** to enter annotation interface
4. Verify images load correctly
5. Verify pre-annotations display correctly (bounding boxes, labels, etc.)

#### 2. Check Data Storage

Verify data is correctly uploaded to SeaweedFS S3:

```bash
# Access S3 via kubectl port-forward
kubectl port-forward -n cvat svc/seaweed-s3-service 8333:80 &
sleep 2

# List files in bucket (view first 20)
curl -s http://localhost:8333/cvat-data/?prefix=2D-Print-Album/ | grep -o '<Key>[^<]*</Key>' | head -20

# Expected output:
# <Key>2D-Print-Album/manifest.jsonl</Key>
# <Key>2D-Print-Album/subdirectory-1/image/image001.jpg</Key>
# <Key>2D-Print-Album/subdirectory-1/image/image002.jpg</Key>
# ...

# Stop port-forward
pkill -f "port-forward.*seaweed-s3-service"
```

#### 3. Check Pre-annotation Accuracy

In CVAT annotation interface:

1. Randomly select a few images
2. Check if bounding box positions are accurate
3. Check if labels are correctly assigned
4. Check if annotation attributes (like confidence, track_id) are correct

#### 4. Test Annotation Editing Functions

1. Try modifying existing bounding boxes
2. Add new annotations
3. Delete annotations
4. Save changes (Ctrl+S)
5. Refresh page, confirm changes are saved

### Common Issues Troubleshooting

#### Issue 1: process.py Error "Cannot find image"

**Cause**: Image file doesn't exist or path is incorrect

**Solution**:
```bash
# Check data directory structure
tree data/2D-Print-Album/ -L 3

# Ensure each subdirectory has image/ and label/ folders
# Ensure filename in JSON file matches actual image filename (without extension)
```

#### Issue 2: upload_s3.py Error "Missing required environment variables"

**Cause**: `.env` file not configured or variables missing

**Solution**:
```bash
# Check if .env file exists
cat .env

# Ensure contains the following variables:
# S3_ENDPOINT=http://s3.seaweedfs.local
# ACCESS_KEY=your_access_key
# SECRET_KEY=your_secret_key
# BUCKET_NAME=cvat-data
```

#### Issue 3: import.py Error "Project 'XXX' not found"

**Cause**: Project not created in CVAT or name mismatch

**Solution**:
1. Login to CVAT Web UI to check if project exists
2. Confirm project name exactly matches `project_name` in script (case-sensitive)
3. If project doesn't exist, manually create project

#### Issue 4: import.py Error "Cloud storage 'XXX' not found"

**Cause**: Cloud Storage not configured in CVAT or name mismatch

**Solution**:
1. Login to CVAT Web UI → **Cloud storages** to check if configured
2. Confirm storage name exactly matches `cloud_storage_name` in script
3. If not configured, refer to "Step 4: Configure Cloud Storage" for configuration

#### Issue 5: Pre-annotation Import Failed

**Cause**: Image paths in XML don't match images in task, or labels don't match

**Solution**:
```bash
# Check image path format in XML
grep '<image.*name=' data/2D-Print-Album/ui_annotations.xml | head -5

# Expected format: <image id="0" name="2D-Print-Album/subdirectory-1/image/image001.jpg" ...>
# Path should match path in manifest.jsonl

# Check if project labels match labels in XML
# Login to CVAT Web UI → Projects → View project labels
```

#### Issue 6: Task Processing Timeout

**Cause**: Too many images or insufficient server performance

**Solution**:
```python
# Increase max_wait parameter (in import.py script)
max_wait = 3600  # Increase to 1 hour

# Or reduce number of images per task
# Split data into multiple smaller tasks
```

### Performance Tuning Recommendations

#### 1. Increase Worker Replicas

For high concurrency scenarios, increase CVAT worker count:

```bash
# Edit values.yaml or use --set parameters
helm upgrade cvat . \
  --namespace cvat \
  --set cvat.backend.worker.import.replicas=4 \
  --set cvat.backend.worker.export.replicas=4 \
  --set cvat.backend.worker.chunks.replicas=4 \
  --reuse-values

# Verify scaling
kubectl get pods -n cvat -l tier=backend
```

#### 2. Adjust Script Parallelism Parameters

Adjust parallel thread count based on your hardware configuration:

```python
# process.py - Data processing parallelism
workers = 8  # CPU-intensive task, recommended to set to number of CPU cores

# upload_s3.py - Upload parallelism
max_workers = 30  # I/O-intensive task, can set larger value
```

#### 3. Adjust Image Quality

Lowering image quality can speed up upload and annotation:

```python
# import.py - Image quality parameter
image_quality = 30  # Lower quality (1-100), suitable for quick preview
# Note: Too low quality may affect annotation accuracy
```

---

## Integration Verification

### Complete System Health Check

Run the following script for comprehensive check:

```bash
#!/bin/bash
# File: /tmp/check-cvat-health.sh

NAMESPACE="cvat"
RELEASE="cvat-seaweedfs"

echo "=== CVAT + SeaweedFS Health Check ==="
echo ""

# 1. Check all Pods
echo "1. Check Pod status..."
kubectl get pods -n $NAMESPACE -o wide

# 2. Check Services
echo ""
echo "2. Check Services..."
kubectl get svc -n $NAMESPACE

# 3. Check Ingress
echo ""
echo "3. Check Ingress..."
kubectl get ingress -n $NAMESPACE

# 4. Check PVC
echo ""
echo "4. Check Persistent Volume Claims..."
kubectl get pvc -n $NAMESPACE

# 5. Test SeaweedFS Master
echo ""
echo "5. Test SeaweedFS Master..."
kubectl run curl-test --image=curlimages/curl:latest --rm -it --restart=Never -n $NAMESPACE -- \
  curl -s http://${RELEASE}-seaweed-master:9333/cluster/status | head -20

# 6. Test S3 Gateway
echo ""
echo "6. Test S3 Gateway..."
kubectl run curl-test --image=curlimages/curl:latest --rm -it --restart=Never -n $NAMESPACE -- \
  curl -s -I http://seaweed-s3-service/

# 7. Test CVAT Backend
echo ""
echo "7. Test CVAT Backend..."
kubectl run curl-test --image=curlimages/curl:latest --rm -it --restart=Never -n $NAMESPACE -- \
  curl -s -I http://${RELEASE}-backend-service:8080/api/server/about

# 8. Test PostgreSQL
echo ""
echo "8. Test PostgreSQL connection..."
POSTGRES_POD=$(kubectl get pod -n $NAMESPACE -l app.kubernetes.io/name=postgresql -o jsonpath='{.items[0].metadata.name}')
kubectl exec -n $NAMESPACE $POSTGRES_POD -- pg_isready -U cvat

# 9. Resource usage
echo ""
echo "9. Node resource usage..."
kubectl top nodes

echo ""
echo "10. Pod resource usage..."
kubectl top pods -n $NAMESPACE --sort-by=memory | head -15

echo ""
echo "=== Health check completed ==="
```

Run check:

```bash
chmod +x /tmp/check-cvat-health.sh
/tmp/check-cvat-health.sh
```

---

## Troubleshooting

### Common Issue Diagnosis Process

#### Issue 1: Pod in CrashLoopBackOff State

```bash
# 1. View Pod details
kubectl describe pod -n cvat <POD_NAME>

# 2. View logs
kubectl logs -n cvat <POD_NAME> --previous

# 3. Common causes and solutions:
# - Configuration error: Check ConfigMap/Secret
# - Dependent services not ready: Ensure PostgreSQL, Kvrocks, SeaweedFS running normally
# - Insufficient resources: Check node resources (kubectl top node)
# - Permission issues: Check hostPath directory permissions
```

#### Issue 2: Ingress Cannot Be Accessed

```bash
# 1. Check Traefik status
kubectl get pods -n kube-system -l app.kubernetes.io/name=traefik

# 2. Check Ingress configuration
kubectl describe ingress -n cvat

# 3. Test Service direct connection
kubectl run curl-test --image=curlimages/curl:latest --rm -it --restart=Never -n cvat -- \
  curl -s http://cvat-backend-service:8080/api/server/about

# 4. Check DNS resolution
nslookup cvat.local
ping cvat.local

# 5. Check firewall
sudo iptables -L -n | grep 80
```

#### Issue 3: CVAT Cannot Connect to SeaweedFS S3

```bash
# 1. Check environment variables
kubectl exec -n cvat $(kubectl get pod -n cvat -l component=server -o jsonpath='{.items[0].metadata.name}') -- \
  env | grep AWS

# Expected output:
# AWS_S3_ENDPOINT_URL=http://seaweed-s3-service:80
# AWS_ACCESS_KEY_ID=...
# AWS_SECRET_ACCESS_KEY=...
# AWS_S3_REGION=us-east-1

# 2. Test network connection
kubectl exec -n cvat $(kubectl get pod -n cvat -l component=server -o jsonpath='{.items[0].metadata.name}') -- \
  nc -zv seaweed-s3-service 80

# 3. Check Secret
kubectl get secret -n cvat seaweedfs-s3-secret -o yaml

# 4. Restart CVAT Backend
kubectl rollout restart deployment -n cvat -l component=server
```

---

## Next Steps

Congratulations! You have successfully deployed K3S + CVAT + SeaweedFS infrastructure.

### Recommended Next Steps

1. **Configure Airflow Automation**
   - Automate data import, task creation, result export workflows

2. **Set Up Rclone Data Sync**
   - Implement HDD ↔ SSD data synchronization and backup

3. **Configure Monitoring and Alerting**
   - Deploy Prometheus + Grafana
   - Set up resource usage alerts
   - Configure log aggregation (ELK/Loki)

4. **Optimize Performance**
   - Adjust Worker replica count based on actual load
   - Configure HPA (Horizontal Pod Autoscaler)
   - Tune PostgreSQL parameters

5. **Security Hardening**
   - Enable HTTPS (configure TLS certificates)
   - Implement RBAC permission control
   - Regularly update S3 access keys
   - Configure Network Policies

### Quick Reference Commands

```bash
# View all service status
kubectl get all -n cvat

# Restart specific service
kubectl rollout restart deployment -n cvat <DEPLOYMENT_NAME>

# View logs
kubectl logs -n cvat -l component=<COMPONENT_NAME> --tail=100 -f

# Enter Pod for debugging
kubectl exec -it -n cvat <POD_NAME> -- bash

# Port forward (local access to service)
kubectl port-forward -n cvat svc/<SERVICE_NAME> <LOCAL_PORT>:<SERVICE_PORT>

# Scale replica count
kubectl scale deployment -n cvat <DEPLOYMENT_NAME> --replicas=<N>

# View resource usage
kubectl top pods -n cvat
kubectl top nodes
```

### Useful Resources

- **CVAT Official Documentation**: https://docs.cvat.ai/
- **SeaweedFS Documentation**: https://github.com/seaweedfs/seaweedfs/wiki
- **K3s Documentation**: https://docs.k3s.io/
- **Helm Documentation**: https://helm.sh/docs/

### Support and Feedback

If you encounter issues or need help:

1. Collect logs (using the `collect-logs.sh` script above)
2. Review troubleshooting section
3. Search related component GitHub Issues
4. Contact system administrator or development team

---

**Document Maintainer**: AI Team  
**Last Verified**: 2026-01-21  
**Applicable Versions**: 
- K3s v1.27+
- CVAT v2.54.0
- SeaweedFS 3.63
- Helm v3.12+
