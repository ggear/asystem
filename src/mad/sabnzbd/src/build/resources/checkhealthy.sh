/asystem/etc/checkexecuting.sh "${POSITIONAL_ARGS[@]}" &&
  [ -f "/downloads/.sabnzbd" ] &&
  [ "$(curl -s -o /dev/null -w '%{http_code}' "https://sabnzbd.proxy.janeandgraham.com/sabnzbd/")" != "403" ]
