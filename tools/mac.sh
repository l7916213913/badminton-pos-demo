#!/bin/bash
# 羽球館 POS（Mac）：啟動、停止、開機自動啟動、解除安裝。Windows 用的是同資料夾的 .ps1。
# 用法：mac.sh start [--no-browser] [--quiet] | stop [--quiet] | restart | autostart | no-autostart | uninstall | find-python
# 注意：Mac 內建的是 bash 3.2，這裡不能用 bash 4 以後才有的語法。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${POS_PORT:-3200}"
URL="http://localhost:$PORT"
LOG_DIR="$ROOT/data/logs"
LABEL="tw.court.pos"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
QUIET=0
NO_BROWSER=0
CMD="${1:-start}"
[ $# -gt 0 ] && shift
for a in "$@"; do
    case "$a" in
        --quiet) QUIET=1 ;;
        --no-browser) NO_BROWSER=1 ;;
    esac
done

say() { [ "$QUIET" = 1 ] || printf '%s\n' "$*"; }

pos_ready() {
    local h
    h="$(curl -fsS -m 2 "http://127.0.0.1:$PORT/api/health" 2>/dev/null)" || return 1
    case "$h" in *courtpos*ready*) return 0 ;; esac
    return 1
}

listen_pids() { lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null; }

is_python() { ps -p "$1" -o comm= 2>/dev/null | grep -qi python; }

# 找 Python 3.9 以上（只用標準函式庫，不用另外裝套件）。
# /usr/bin/python3 在沒裝「開發者工具」時只是個會跳安裝視窗的空殼，先確認裝了才用。
find_python() {
    local c
    for c in "${POS_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 \
             /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
             "$(command -v python3 2>/dev/null)" /usr/bin/python3; do
        [ -n "$c" ] && [ -x "$c" ] || continue
        if [ "$c" = /usr/bin/python3 ] && [ -z "${POS_PYTHON:-}" ] && ! xcode-select -p >/dev/null 2>&1; then
            continue
        fi
        if "$c" -c 'import sys, sqlite3; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
            printf '%s\n' "$c"
            return 0
        fi
    done
    return 1
}

rotate_log() {
    local f="$LOG_DIR/$1"
    if [ -f "$f" ] && [ "$(wc -c < "$f" | tr -d ' ')" -gt 5242880 ]; then mv -f "$f" "$f.1"; fi
}

do_start() {
    say "羽球館 POS 啟動中…"
    if pos_ready; then
        say "[OK] POS 已經在執行：$URL"
    elif [ -n "$(listen_pids)" ]; then
        say "[錯誤] Port $PORT 被別的程式占用，POS 沒有啟動。請關掉那個程式，或聯絡管理員。"
        return 2
    else
        local py child i ok=0
        if ! py="$(find_python)"; then
            say "[錯誤] 找不到 Python 3.9 以上。請打開「終端機」輸入 xcode-select --install 安裝開發者工具，"
            say "       或到 https://www.python.org 下載安裝 Python，裝好後再啟動一次。"
            return 3
        fi
        mkdir -p "$LOG_DIR"
        rotate_log server.out.log
        rotate_log server.err.log
        cd "$ROOT" || return 1
        PYTHONIOENCODING=utf-8 PYTHONUNBUFFERED=1 nohup "$py" -m server.app \
            > "$LOG_DIR/server.out.log" 2> "$LOG_DIR/server.err.log" < /dev/null &
        child=$!
        for i in $(seq 1 40); do
            sleep 0.5
            if pos_ready; then ok=1; break; fi
            kill -0 "$child" 2>/dev/null || break
        done
        if [ "$ok" != 1 ]; then
            say "[錯誤] POS 啟動失敗，請看日誌：$LOG_DIR/server.err.log"
            [ "$QUIET" = 1 ] || tail -n 15 "$LOG_DIR/server.err.log" 2>/dev/null | sed 's/^/  /'
            return 1
        fi
        say "[OK] POS 已在背景啟動：$URL"
    fi
    if [ "$NO_BROWSER" != 1 ] && [ "$(uname)" = Darwin ]; then open "$URL"; fi
    return 0
}

do_stop() {
    local pidf="$ROOT/data/pos.pid" stopped=0 p i
    if [ -f "$pidf" ]; then
        p="$(tr -dc '0-9' < "$pidf")"
        if [ -n "$p" ] && is_python "$p"; then kill "$p" 2>/dev/null && stopped=1; fi
        rm -f "$pidf"
    fi
    if [ "$stopped" = 0 ]; then
        # 沒有 pid 檔時，用 port 找；只停 python，不誤殺別的程式
        for p in $(listen_pids); do
            if is_python "$p"; then kill "$p" 2>/dev/null && stopped=1; fi
        done
    fi
    if [ "$stopped" = 1 ]; then
        for i in $(seq 1 20); do
            [ -z "$(listen_pids)" ] && break
            sleep 0.25
        done
        for p in $(listen_pids); do is_python "$p" && kill -9 "$p" 2>/dev/null; done
        say "[OK] POS 已停止"
    else
        say "POS 本來就沒有在執行"
    fi
    return 0
}

xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

do_autostart() {
    mkdir -p "$HOME/Library/LaunchAgents" "$LOG_DIR"
    local script log
    script="$(xml_escape "$ROOT/tools/mac.sh")"
    log="$(xml_escape "$LOG_DIR/autostart.log")"
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array><string>/bin/bash</string><string>$script</string><string>start</string><string>--no-browser</string><string>--quiet</string></array>
    <key>RunAtLoad</key><true/>
    <key>AbandonProcessGroup</key><true/>
    <key>StandardOutPath</key><string>$log</string>
    <key>StandardErrorPath</key><string>$log</string>
</dict>
</plist>
EOF
    say "[OK] 已設定開機自動啟動：下次登入 Mac 會在背景啟動 POS。"
    say "     Mac 右上角可能跳出「已加入背景項目」的通知，這是正常的。"
}

do_no_autostart() {
    if [ -f "$PLIST" ]; then
        launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1
        rm -f "$PLIST"
        say "[OK] 已取消開機自動啟動"
    else
        say "本來就沒有設定開機自動啟動"
    fi
}

do_uninstall() {
    local ans data dest keep=1
    say "=== 解除安裝 羽球館 POS ==="
    say "安裝位置：$ROOT"
    if [ ! -f "$ROOT/server/app.py" ] || [ ! -f "$ROOT/tools/mac.sh" ]; then
        say "[錯誤] 這個資料夾看起來不是 POS 的安裝位置，沒有動任何東西。"; return 1
    fi
    if [ -d "$ROOT/.git" ]; then
        say "[錯誤] 這是開發中的程式資料夾（有 .git），不能用解除安裝。"; return 1
    fi
    read -r -p "確定要解除安裝？（Y/N）" ans
    case "$ans" in [Yy]*) ;; *) say "已取消，沒有動任何東西。"; return 0 ;; esac
    data="$ROOT/data"
    if [ -d "$data" ]; then
        say ""
        say "營業資料（交易、日結、商品、人員、備份）在 data 資料夾。"
        say "  1 = 先搬到桌面保留，再解除安裝（預設，建議）"
        say "  2 = 連資料一起永久刪除"
        read -r -p "請選 1 或 2：" ans
        if [ "$ans" = 2 ]; then
            read -r -p "永久刪除後無法復原。確定請輸入 DELETE：" ans
            if [ "$ans" = DELETE ]; then keep=0; else say "沒有輸入 DELETE，改成保留資料。"; fi
        fi
    fi
    say "停止 POS…"
    QUIET=1 do_stop
    QUIET=1 do_no_autostart
    if [ -d "$data" ] && [ "$keep" = 1 ]; then
        mkdir -p "$HOME/Desktop"
        dest="$HOME/Desktop/羽球館POS資料備份-$(date +%Y%m%d-%H%M)"
        if ! mv "$data" "$dest"; then
            say "[錯誤] 營業資料搬不出來，為了安全沒有刪除任何東西。"; return 1
        fi
        say "[OK] 營業資料已搬到：$dest"
        say "     之後重新安裝，把這個資料夾的內容放回安裝位置的 data 資料夾即可接著用。"
    fi
    rm -f "$HOME/Desktop/羽球館 POS.command"
    rm -rf "$ROOT"
    say ""
    say "[OK] 解除安裝完成。"
}

case "$CMD" in
    start) do_start ;;
    stop) do_stop ;;
    restart) do_stop; sleep 1; do_start ;;
    autostart) do_autostart ;;
    no-autostart) do_no_autostart ;;
    uninstall) do_uninstall ;;
    find-python) find_python ;;
    *) echo "用法：mac.sh start|stop|restart|autostart|no-autostart|uninstall"; exit 64 ;;
esac
