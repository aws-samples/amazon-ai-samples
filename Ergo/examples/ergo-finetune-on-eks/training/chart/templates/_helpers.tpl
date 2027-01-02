{{/* Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved. SPDX-License-Identifier: MIT-0 */}}
{{- define "ergo.placement" -}}
{{- with .Values.nodeSelector }}
nodeSelector: {{ toJson . }}
{{- end }}
{{- with .Values.tolerations }}
tolerations: {{ toJson . }}
{{- end }}
{{- end }}

{{/* Init container that copies the original weights from S3 to the node. A second run only checks them. */}}
{{- define "ergo.fetchWeights" -}}
- name: fetch-weights
  image: {{ .Values.awsCliImage }}
  command: ["aws", "s3", "sync", {{ required "s3.weightsUri is required" .Values.s3.weightsUri | quote }}, "/models/Ergo", "--only-show-errors"]
  volumeMounts:
    - { name: weights, mountPath: /models/Ergo }
{{- end }}

{{- define "ergo.nodeVolumes" -}}
- name: weights
  hostPath: { path: {{ .Values.node.weightsHostPath | quote }}, type: DirectoryOrCreate }
- name: work
  hostPath: { path: {{ .Values.node.workHostPath | quote }}, type: DirectoryOrCreate }
{{- end }}
