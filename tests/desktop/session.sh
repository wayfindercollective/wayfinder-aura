#!/bin/bash
# Inside the container: a KWin Wayland desktop with Xwayland and the KDE portal,
# one program in it, then the driver. usage: session.sh <case>
case=$1
echo "KWIN $(rpm -q --qf '%{VERSION}' kwin)"
export HOME=/root XDG_RUNTIME_DIR=/run/u; mkdir -p -m700 $XDG_RUNTIME_DIR; mkdir -p -m1777 /tmp/.X11-unix
export XDG_CURRENT_DESKTOP=KDE XDG_SESSION_TYPE=wayland XDG_SESSION_DESKTOP=KDE
export KDE_FULL_SESSION=true KDE_SESSION_VERSION=6 LANG=C.UTF-8 QT_FORCE_STDERR_LOGGING=1
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
dbus-daemon --session --address=$DBUS_SESSION_BUS_ADDRESS --fork
# A copy drops the file capabilities that stop kwin_wayland starting in a container.
cp /usr/bin/kwin_wayland /tmp/kwin_wayland
mkdir -p ~/.config; printf '[Xwayland]\nXwaylandEisNoPrompt=true\n' > ~/.config/kwinrc
env -u KDE_FULL_SESSION -u XDG_CURRENT_DESKTOP -u XDG_SESSION_TYPE -u XDG_SESSION_DESKTOP -u KDE_SESSION_VERSION \
    KWIN_COMPOSE=Q KWIN_WAYLAND_NO_PERMISSION_CHECKS=1 QT_LOGGING_RULES='kwin_scripting.debug=true' \
    /tmp/kwin_wayland --virtual --width 1280 --height 800 --xwayland --socket wayland-9 > /tmp/kwin.log 2>&1 &
for i in $(seq 80); do [ -S $XDG_RUNTIME_DIR/wayland-9 ] && ls /tmp/.X11-unix/X* >/dev/null 2>&1 && break; sleep .25; done
export WAYLAND_DISPLAY=wayland-9 DISPLAY=:0 QT_QPA_PLATFORM=wayland
export XAUTHORITY=$(ls -t $XDG_RUNTIME_DIR/xauth_* 2>/dev/null | head -1)
dbus-update-activation-environment --all 2>/dev/null
/usr/libexec/xdg-desktop-portal-kde > /tmp/portal-kde.log 2>&1 &
sleep 1.5; /usr/libexec/xdg-desktop-portal > /tmp/portal.log 2>&1 &
sleep 1.5
# The keyboard permission the user would grant once, granted in advance.
for app in "" io.wayfindercollective.WayfinderAura; do
    busctl --user call org.freedesktop.impl.portal.PermissionStore /org/freedesktop/impl/portal/PermissionStore \
        org.freedesktop.impl.portal.PermissionStore SetPermission sbssas kde-authorized true remote-desktop "$app" 1 yes
done

# A new Firefox profile opens with first-run prompts switched on. Keep them away.
mkdir -p /tmp/ff
printf 'user_pref("%s", %s);\n' \
    termsofuse.bypassNotification true \
    browser.aboutwelcome.enabled false \
    browser.shell.checkDefaultBrowser false \
    datareporting.policy.dataSubmissionEnabled false > /tmp/ff/user.js

case $case in
    kwrite)     : > /tmp/note.txt; kwrite /tmp/note.txt > /tmp/app.log 2>&1 & ;;
    x11-kwrite) : > /tmp/note.txt; QT_QPA_PLATFORM=xcb kwrite /tmp/note.txt > /tmp/app.log 2>&1 & ;;
    konsole)
        cat > /tmp/rc <<'RC'
PS1='$ '
# Ctrl+G writes down exactly what stands on the command line, and empties it.
bind -x '"\C-g": printf "%s" "$READLINE_LINE" > /tmp/line.txt; READLINE_LINE=""'
RC
        konsole --separate -e bash --rcfile /tmp/rc -i > /tmp/app.log 2>&1 & ;;
    firefox-textbox) MOZ_ENABLE_WAYLAND=1 firefox --no-remote --profile /tmp/ff file:///check/textbox.html > /tmp/app.log 2>&1 & ;;
    firefox-button)  MOZ_ENABLE_WAYLAND=1 firefox --no-remote --profile /tmp/ff file:///check/button.html > /tmp/app.log 2>&1 & ;;
    *) echo "unknown case $case"; exit 2 ;;
esac

# Aura's own xdotool calls, if it ever makes any, are written down.
mkdir -p /tmp/shim
printf '#!/bin/sh\ncase "$1" in key|type|keydown|keyup) echo "$*" >> /tmp/xdotool.log ;; esac\nexec /usr/bin/xdotool "$@"\n' > /tmp/shim/xdotool
chmod +x /tmp/shim/xdotool
PATH=/tmp/shim:$PATH exec python3 /check/driver.py "$case"
