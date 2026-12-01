{{- define "redline.image" -}}{{ $.Values.image.registry }}redline-{{ .name }}:{{ $.Values.image.tag }}{{- end }}
{{- define "redline.labels" -}}
app.kubernetes.io/part-of: redline
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}
{{- define "redline.env" -}}
- { name: CLICKHOUSE_URL, value: {{ .Values.dataStores.clickhouseUrl | quote }} }
- { name: MINIO_URL, value: {{ .Values.dataStores.minioUrl | quote }} }
- { name: REDIS_HOST, value: {{ .Values.dataStores.redisHost | quote }} }
- { name: OIDC_ISSUER, value: {{ .Values.dataStores.oidcIssuer | quote }} }
- { name: OIDC_JWKS_URL, value: {{ .Values.dataStores.oidcJwksUrl | quote }} }
- { name: OIDC_AUDIENCE, value: redline-api }
- { name: KEYCLOAK_URL, value: {{ .Values.dataStores.keycloakUrl | quote }} }
- { name: CLASSIFICATION, value: {{ .Values.classification | quote }} }
- { name: LLM_URL, value: {{ .Values.llm.url | quote }} }
- { name: LLM_MODEL, value: {{ .Values.llm.model | quote }} }
{{- range $k := list "DATABASE_URL" "CLICKHOUSE_PASSWORD" "MINIO_ROOT_USER" "MINIO_ROOT_PASSWORD" "KEYCLOAK_API_CLIENT_SECRET" "REDLINE_LICENSE" }}
- name: {{ $k }}
  valueFrom: { secretKeyRef: { name: {{ $.Values.existingSecret }}, key: {{ $k }} } }
{{- end }}
{{- end }}
{{- define "redline.podSecurity" -}}
securityContext: { runAsNonRoot: true, runAsUser: 10001, seccompProfile: { type: RuntimeDefault } }
{{- end }}
{{- define "redline.containerSecurity" -}}
securityContext: { allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: { drop: [ALL] } }
{{- end }}
