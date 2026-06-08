{{/*
Recommended Kubernetes labels (minus component). Usage:
    labels:
      {{- include "alloya.labels" . | nindent 4 }}
      app.kubernetes.io/component: backend
*/}}
{{- define "alloya.labels" -}}
app.kubernetes.io/name: alloya
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: alloya
{{- end -}}

{{/*
Selector labels — narrow subset that must never change on rollout.
*/}}
{{- define "alloya.selectorLabels" -}}
app.kubernetes.io/name: alloya
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
Pod securityContext — admits under PodSecurity ``restricted``.
*/}}
{{- define "alloya.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: 1000
runAsGroup: 1000
fsGroup: 1000
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "alloya.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: false
runAsNonRoot: true
runAsUser: 1000
capabilities:
  drop:
    - ALL
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/*
Restricted-PSS container context WITHOUT pinning runAsUser — for infra
images that declare their own USER (postgres=70, valkey=999, minio=1000).
The pod-level securityContext in each StatefulSet fills in
the right fsGroup so mounted PVCs are writable.
*/}}
{{- define "alloya.infraContainerSecurityContext" -}}
allowPrivilegeEscalation: false
runAsNonRoot: true
capabilities:
  drop:
    - ALL
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/*
TLS Secret name for the IngressRoute — the cert-manager ``Certificate`` writes
the issued cert here and the IngressRoute reads it. Both must agree, so derive
it in one place. Overridable via ``traefik.ingressRoute.tls.secretName``.
*/}}
{{- define "alloya.tlsSecretName" -}}
{{- .Values.traefik.ingressRoute.tls.secretName | default (printf "%s-tls" .Release.Name) -}}
{{- end -}}

{{/*
Service-account name for a workload — ``{release}-{component}``. Used by
the Deployment/StatefulSet spec and by the matching ServiceAccount object.
Keeps names consistent across both.
*/}}
{{- define "alloya.serviceAccountName" -}}
{{- printf "%s-%s" .Release.Name .Component -}}
{{- end -}}

{{/*
Soft topology spread for a component — across nodes, then zones. ScheduleAnyway
so it never blocks scheduling on a small or single-zone cluster (Timeweb today).
Usage: {{ include "alloya.topologySpread" (dict "Release" .Release "Component" "backend") | nindent 6 }}
*/}}
{{- define "alloya.topologySpread" -}}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        app.kubernetes.io/name: alloya
        app.kubernetes.io/instance: {{ .Release.Name }}
        app.kubernetes.io/component: {{ .Component }}
  - maxSkew: 1
    topologyKey: topology.kubernetes.io/zone
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        app.kubernetes.io/name: alloya
        app.kubernetes.io/instance: {{ .Release.Name }}
        app.kubernetes.io/component: {{ .Component }}
{{- end -}}

{{/*
Resources for init containers — tiny ``nc``-style wait-for-service probes and
the MinIO bucket-init ``mc`` command. Setting these silences kube-linter
``unset-cpu-requirements`` / ``unset-memory-requirements`` and prevents these
containers from being scheduled at random QoS class (BestEffort → first to
evict under memory pressure). CPU has no limit on purpose — we don't want
a stuck wait-loop to get throttled on busy nodes.
*/}}
{{- define "alloya.initContainerResources" -}}
resources:
  requests:
    cpu: "10m"
    memory: "16Mi"
  limits:
    memory: "32Mi"
{{- end -}}

{{/*
OTel resource attributes from the k8s downward API (per-pod/node correlation).
$(VAR) is expanded by kubelet at runtime, so K8S_* must precede OTEL_RESOURCE_ATTRIBUTES.
*/}}
{{- define "alloya.otelResourceEnv" -}}
- name: K8S_POD_NAME
  valueFrom:
    fieldRef:
      fieldPath: metadata.name
- name: K8S_NODE_NAME
  valueFrom:
    fieldRef:
      fieldPath: spec.nodeName
- name: OTEL_RESOURCE_ATTRIBUTES
  value: "k8s.pod.name=$(K8S_POD_NAME),k8s.node.name=$(K8S_NODE_NAME)"
{{- end -}}
