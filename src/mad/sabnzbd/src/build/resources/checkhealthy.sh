/asystem/etc/checkexecuting.sh "${POSITIONAL_ARGS[@]}" &&
  [ -f "/downloads/.sabnzbd" ] &&
  curl -s "http://${SABNZBD_SERVICE_PROD}:${SABNZBD_HTTP_PORT}/sabnzbd/api?output=json&apikey=${SABNZBD_API_KEY}&mode=warnings" | jq -e '[.warnings[]? | select(.time > now - 600 and (.text | startswith("Refused connection")))] | length == 0' >/dev/null
