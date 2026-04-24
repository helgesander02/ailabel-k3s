{{/*
Chart name
*/}}
{{- define "cvat-controller.name" -}}
{{- default .Chart.Name | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Fullname
*/}}
{{- define "cvat-controller.fullname" -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "cvat-controller.labels" -}}
app.kubernetes.io/name: {{ include "cvat-controller.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Image
*/}}
{{- define "cvat-controller.image" -}}
{{- printf "%s:%s" .Values.image.repository (.Values.image.tag | default .Chart.AppVersion) }}
{{- end }}

{{/*
CVAT credentials secret name
*/}}
{{- define "cvat-controller.cvatSecretName" -}}
{{- if .Values.cvat.auth.existingSecret }}
{{- .Values.cvat.auth.existingSecret }}
{{- else }}
{{- printf "%s-cvat-credentials" (include "cvat-controller.fullname" .) }}
{{- end }}
{{- end }}

{{/*
S3 credentials secret name
*/}}
{{- define "cvat-controller.s3SecretName" -}}
{{- .Values.s3.auth.existingSecret | default (printf "%s-s3-credentials" (include "cvat-controller.fullname" .)) }}
{{- end }}

{{/*
Common environment variables
*/}}
{{- define "cvat-controller.env" -}}
- name: CVAT_HOST
  value: {{ .Values.cvat.host | quote }}
- name: CVAT_USERNAME
  valueFrom:
    secretKeyRef:
      name: {{ include "cvat-controller.cvatSecretName" . }}
      key: username
- name: CVAT_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ include "cvat-controller.cvatSecretName" . }}
      key: password
- name: S3_ENDPOINT
  value: {{ .Values.s3.endpointUrl | quote }}
- name: ACCESS_KEY
  valueFrom:
    secretKeyRef:
      name: {{ include "cvat-controller.s3SecretName" . }}
      key: {{ .Values.s3.auth.existingSecretAccessKeyIdKey }}
- name: SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ include "cvat-controller.s3SecretName" . }}
      key: {{ .Values.s3.auth.existingSecretSecretAccessKeyKey }}
- name: BUCKET_NAME
  value: {{ .Values.s3.bucketName | quote }}
- name: PYTHONUNBUFFERED
  value: "1"
{{- end }}
