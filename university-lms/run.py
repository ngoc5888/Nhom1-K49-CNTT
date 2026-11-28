import sys
import os

# Set UTF-8 output encoding for Windows stdout if possible
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

# Add app directory to sys.path
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app'))

from app import create_app
from seed import seed_database
from database import DB_PATH

if __name__ == '__main__':
    # Auto seed if database is missing or empty
    if not os.path.exists(DB_PATH) or os.path.getsize(DB_PATH) == 0:
        print("Database missing or empty. Initializing and seeding demo data...")
        seed_database()

    app = create_app()

    import socket

    def get_lan_ip():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(('8.8.8.8', 80))
            ip = s.getsockname()[0]
        except Exception:
            ip = '127.0.0.1'
        finally:
            s.close()
        return ip

    lan_ip = get_lan_ip()
    port = int(os.environ.get('PORT', 5000))
    debug_mode = os.environ.get('FLASK_DEBUG', '0') == '1'
    host = os.environ.get('FLASK_HOST', '0.0.0.0')
    print("==================================================")
    print("   UNIVERSITY LMS SERVER ĐANG HOẠT ĐỘNG")
    print(f" - Cục bộ trên máy (Local):       http://127.0.0.1:{port}")
    print(f" - Mạng nội bộ LAN / Wi-Fi:        http://{lan_ip}:{port}")
    print(f" - Chế độ Debug:                  {'ON' if debug_mode else 'OFF (Production Safe)'}")
    print("==================================================")
    app.run(host=host, port=port, debug=debug_mode)
