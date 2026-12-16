/asystem/etc/checkexecuting.sh "${POSITIONAL_ARGS[@]}" &&
  [ -f "/downloads/.sabnzbd" ] &&
  case "$(curl -s -o /dev/null -w '%{http_code}' "https://sabnzbd.proxy.janeandgraham.com/sabnzbd/")" in 200 | 000) true ;; *) false ;; esac
