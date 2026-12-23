{{- define "demo.fullname" -}}
{{- printf "%s-%s" .Release.Name "demo" | trunc 63 | trimSuffix "-" -}}
{{- end -}}
