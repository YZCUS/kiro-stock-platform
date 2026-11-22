#!/bin/bash
# 虛擬環境設置腳本

set -e
cd "$(dirname "$0")"

echo "🚀 開始設置 Python 虛擬環境..."

# 檢查當前目錄
echo "📁 當前目錄: $(pwd)"

# 建立虛擬環境（如果不存在）
if [ ! -d ".venv" ]; then
    echo "🔧 建立虛擬環境..."
    python3.11 -m venv .venv
    echo "✅ 虛擬環境建立完成"
else
    echo "📦 虛擬環境已存在"
fi

# 激活虛擬環境
echo "🔌 激活虛擬環境..."
source .venv/bin/activate

# 檢查 Python 和 pip 版本
echo "🐍 Python 版本: $(python --version)"
echo "📦 pip 版本: $(pip --version)"

echo "📋 安裝鎖定版本的後端依賴與開發工具..."
python -m pip install --require-hashes --only-binary=:all: -r requirements-dev.txt
python -m pip check

# 驗證關鍵套件安裝
echo "🔍 驗證關鍵套件安裝..."

python -c "
import sys
packages_to_check = [
    'fastapi', 'uvicorn', 'sqlalchemy', 'redis',
    'pandas', 'numpy', 'pydantic'
]

failed_imports = []
for package in packages_to_check:
    try:
        __import__(package)
        print(f'✅ {package}')
    except ImportError:
        print(f'❌ {package}')
        failed_imports.append(package)

if failed_imports:
    print(f'⚠️  以下套件導入失敗: {failed_imports}')
    sys.exit(1)
else:
    print('🎉 所有關鍵套件都已成功安裝！')
"

echo ""
echo "🎯 環境設置完成！"
echo ""
echo "💡 使用方法："
echo "   1. 激活虛擬環境: source .venv/bin/activate"
echo "   2. 執行應用程式: python -m uvicorn app.main:app --reload"
echo "   3. 退出虛擬環境: deactivate"
echo ""
echo "🔗 有用的端點："
echo "   • API 文檔: http://localhost:8000/docs"
echo "   • 健康檢查: http://localhost:8000/health"
echo "   • WebSocket 統計: http://localhost:8000/websocket/stats"
