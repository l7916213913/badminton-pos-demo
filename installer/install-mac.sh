#!/bin/bash
# 羽球館 POS 安裝程式（Mac，不需要系統管理員）。由安裝包裡的「安裝（Mac）.command」呼叫。
# 程式與資料裝在 ~/Library/Application Support/CourtPOS；重裝或升級時保留原有資料（data 資料夾）。
# Mac 版不帶 Python（安裝包裡的 python 資料夾是 Windows 用的），用這台 Mac 的 Python 3.9 以上。
set -u
PKG="$(cd "$(dirname "$0")" && pwd)"
SRC="$PKG/app"
TARGET="${POS_INSTALL_TARGET:-$HOME/Library/Application Support/CourtPOS}"
APP_NAME="羽球館 POS"

fail() { echo "[錯誤] $*"; read -r -p "按 Enter 結束" _; exit 1; }

[ -f "$SRC/VERSION.txt" ] && [ -f "$SRC/server/app.py" ] && [ -f "$SRC/tools/mac.sh" ] \
    || fail "安裝包不完整：找不到 app 資料夾。請把整個壓縮檔解壓縮後，再雙擊「安裝（Mac）.command」。"
VERSION="$(tr -d '\r\n' < "$SRC/VERSION.txt")"
echo "=== $APP_NAME 安裝（Mac，版本 $VERSION）==="
echo "安裝位置：$TARGET"
if [ "$(uname)" != Darwin ] && [ -z "${POS_ALLOW_NON_MAC:-}" ]; then
    fail "這是 Mac 用的安裝程式；Windows 請雙擊「安裝.cmd」。"
fi

# 1. Python：Mac 內建的要先裝「開發者工具」才有
if ! PY="$(/bin/bash "$SRC/tools/mac.sh" find-python)"; then
    echo ""
    echo "這台 Mac 還沒有 Python 3.9 以上，POS 需要它才能執行。"
    echo "接下來會跳出「安裝指令列開發者工具」的視窗：按「安裝」，等它跑完（約 5～15 分鐘），"
    echo "再雙擊一次「安裝（Mac）.command」。"
    echo "（也可以改到 https://www.python.org 下載安裝 Python。）"
    xcode-select --install >/dev/null 2>&1
    read -r -p "按 Enter 結束" _
    exit 1
fi
echo "[OK] 使用 Python：$PY"

# 2. 已經裝過：先停掉 POS；別的 POS（例如開發用的那份）占著 port 就不裝
PORT="${POS_PORT:-3200}"
UPGRADE=0
[ -f "$TARGET/data/pos.sqlite" ] && UPGRADE=1
if [ -f "$TARGET/tools/mac.sh" ]; then
    echo "偵測到舊版，先停止 POS…"
    /bin/bash "$TARGET/tools/mac.sh" stop --quiet
fi
HEALTH="$(curl -fsS -m 2 "http://127.0.0.1:$PORT/api/health" 2>/dev/null)"
case "$HEALTH" in
    *courtpos*)
        OTHER_PID="$(printf '%s' "$HEALTH" | sed -n 's/.*"pid": *\([0-9][0-9]*\).*/\1/p')"
        OTHER_DIR="$(lsof -a -p "$OTHER_PID" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')"
        fail "這台電腦已經有另一份 POS 在執行（${OTHER_DIR:-程序 $OTHER_PID}）。請先關掉那份再安裝。" ;;
esac

# 3. 複製程式（data 另外處理；python 資料夾是 Windows 用的，不複製）
mkdir -p "$TARGET" || fail "建立安裝資料夾失敗：$TARGET"
echo "複製程式檔…"
rsync -a --exclude '/data' --exclude '/python' "$SRC/" "$TARGET/" || fail "複製失敗。請確認 POS 已關閉後再試一次。"
if [ "$UPGRADE" = 1 ]; then
    echo "[OK] 保留原有營業資料（data 資料夾沒有動）"
else
    rsync -a "$SRC/data/" "$TARGET/data/" || fail "複製初始資料失敗。"
    echo "[OK] 建立初始資料：商品、測試帳號、權限設定"
fi
# 從網路下載的檔案會被 Mac 標成「隔離」，雙擊會被擋；裝好的程式拿掉這個標記，並設成可執行
xattr -dr com.apple.quarantine "$TARGET" 2>/dev/null
chmod +x "$TARGET"/*.command "$TARGET"/tools/*.sh 2>/dev/null

# 4. 桌面捷徑（一個小小的 .command，雙擊就啟動）
mkdir -p "$HOME/Desktop"
LINK="$HOME/Desktop/羽球館 POS.command"
printf '#!/bin/bash\n# 啟動羽球館 POS（安裝程式建立）\nexec /bin/bash "%s/tools/mac.sh" start\n' "$TARGET" > "$LINK" \
    && chmod +x "$LINK" && echo "[OK] 已建立桌面捷徑「羽球館 POS」"

# 5. 開機自動啟動（可選）
read -r -p "要不要設定登入 Mac 後自動啟動 POS？櫃台電腦建議要（Y/N，預設 N）" ANS
case "$ANS" in [Yy]*) /bin/bash "$TARGET/tools/mac.sh" autostart ;; esac

# 6. 啟動
echo ""
/bin/bash "$TARGET/tools/mac.sh" start || fail "POS 沒有啟動成功，請看 $TARGET/data/logs/server.err.log"
echo ""
echo "安裝完成。以後雙擊桌面的「羽球館 POS」啟動；說明在 $TARGET/安裝說明.txt"
echo "這個視窗可以關掉了。"
