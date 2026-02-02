import os
import winreg
import time
import re

def get_steam_path():
    """Получить путь к папке Steam из реестра Windows"""
    try:
        hkey = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\Valve\\Steam")
        steam_path = winreg.QueryValueEx(hkey, "InstallPath")[0]
        winreg.CloseKey(hkey)
        return steam_path
    except WindowsError:
        try:
            # Путь отличный от WOW6432Node
            hkey = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\Valve\\Steam")
            steam_path = winreg.QueryValueEx(hkey, "InstallPath")[0]
            winreg.CloseKey(hkey)
            return steam_path
        except WindowsError:
            print("Не удалось найти путь к Steam в реестре.")
            return None

def get_steam_library_folders():
    """Получить все папки библиотеки Steam из реестра"""
    try:
        steam_path = get_steam_path()
        if not steam_path:
            return []
            
        library_folders = [steam_path]  # Папка установки Steam по умолчанию
        
        # Читаем libraryfolders.vdf
        vdf_path = os.path.join(steam_path, "steamapps", "libraryfolders.vdf")
        if os.path.exists(vdf_path):
            try:
                with open(vdf_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                    # Находим все пути в VDF файле
                    paths = re.findall(r'"path"\s+"([^"]+)"', content)
                    library_folders.extend(paths)
            except Exception as e:
                print(f"Ошибка при чтении файла libraryfolders.vdf: {e}")
                
        return library_folders
    except Exception as e:
        print(f"Ошибка получения папок библиотеки: {e}")
        return []

    
def get_game_name_from_manifest(app_id, library_folders):
    """Получить имя игры из манифестов в библиотеках Steam"""
    manifest_name = f"appmanifest_{app_id}.acf"
    
    for library in library_folders:
        manifest_path = os.path.join(library, "steamapps", manifest_name)
        if os.path.exists(manifest_path):
            try:
                with open(manifest_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                    name_match = re.search(r'"name"\s+"([^"]+)"', content)
                    if name_match:
                        return name_match.group(1)
            except Exception as e:
                print(f"Ошибка чтения манифеста {manifest_path}: {e}")
    return None


def read_new_lines(path, state, max_buffer_chars = 200_000):
    """Чтение новых строк из логов"""
    if not os.path.exists(path):
        return []

    file_size = os.path.getsize(path)
    offset = state.get("offset", 0)

    # если файл стал меньше, значит лог обнулился
    if offset > file_size:
        offset = 0
        state["offset"] = 0
        state["buffer"] = ""

    with open(path, "rb") as f:
        f.seek(offset)
        chunk = f.read()
        state["offset"] = f.tell()

    if not chunk:
        return []

    text = chunk.decode("utf-8", errors="ignore")
    text = (state.get("buffer", "") + text)
    lines = text.splitlines()

    # если последняя строка не заканчивается \n — она может быть недописана
    if not text.endswith("\n") and not text.endswith("\r\n"):
        state["buffer"] = lines.pop() if lines else text
        if len(state["buffer"]) > max_buffer_chars:
            state["buffer"] = state["buffer"][-max_buffer_chars:]
    else:
        state["buffer"] = ""

    return lines


def compile_log_regex():
    """Регулярные выражения для content_log.txt"""
    return {
        # скорость загрузки
        "rate": re.compile(
            r"\[([0-9:\- ]+)\]\s+Current download rate:\s+([0-9]+(?:\.[0-9]+)?)\s+Mbps", re.I
        ),
        # процесс загрузки (скачано/всего), состояние загрузки
        "update_started": re.compile(
            r"\[([0-9:\- ]+)\]\s+AppID\s+(\d+)\s+update started\s*:\s*download\s+(\d+)\s*/\s*(\d+)", re.I
        ),
        # состояние начала загрузки
        "update_changed": re.compile(
            r"\[([0-9:\- ]+)\]\s+AppID\s+(\d+)\s+App update changed\s*:\s*(.*)$", re.I
        ),
        # состояние завершения или приостановки загрузки
        "state_changed": re.compile(
            r"\[([0-9:\- ]+)\]\s+AppID\s+(\d+)\s+state changed\s*:\s*(.*)$", re.I
        ),
        # состояние отмены загрузки
        "update_disabled": re.compile(
            r"\[([0-9:\- ]+)\]\s+AppID\s+(\d+)\s+scheduler update\s*:\s*(.*)$", re.I
        ),
    }


def process_log_lines(lines, per_app, regex, state):
    """Обработка новых строк и обновление per_app"""
    for line in lines:
        m_rate = regex["rate"].search(line)
        if m_rate:
            ts, mbps_s = m_rate.group(1), m_rate.group(2)
            state["rate_mbps"] = float(mbps_s)
            continue
            
        m_upd = regex["update_started"].search(line)
        if m_upd:
            ts, app_id, downloaded_s, total_s = m_upd.group(1), m_upd.group(2), m_upd.group(3), m_upd.group(4)
            entry = per_app.setdefault(app_id, make_entry(app_id))
            entry["downloaded"] = int(downloaded_s)
            entry["total"] = int(total_s)
            entry["timestamp"] = ts
            continue

        m_ch = regex["update_changed"].search(line)
        if m_ch:
            ts, app_id, flags = m_ch.group(1), m_ch.group(2), m_ch.group(3)
            entry = per_app.setdefault(app_id, make_entry(app_id))

            # если уже completed — не меняем статус
            if entry.get("status") == "completed":
                entry["timestamp"] = ts
                continue

            flags_l = flags.lower()

            if "downloading" in flags_l:
                entry["status"] = "downloading"
            elif "stopping" in flags_l:
                if entry["status"] == "downloading":
                    entry["status"] = "suspended"
            elif flags_l.strip() == "none":
                if entry["status"] == "downloading":
                    entry["status"] = "suspended"
            entry["timestamp"] = ts
            continue

        m_state = regex["state_changed"].search(line)
        if m_state:
            ts, app_id, st = m_state.group(1), m_state.group(2), m_state.group(3)
            entry = per_app.setdefault(app_id, make_entry(app_id))
            st_l = st.lower()
            if "fully installed" in st_l:
                entry["status"] = "completed"
            if "suspended" in st_l:
                entry["status"] = "suspended"
            entry["timestamp"] = ts
            continue

        m_dis = regex["update_disabled"].search(line)
        if m_dis:
            ts, app_id, st = m_dis.group(1), m_dis.group(2), m_dis.group(3)
            entry = per_app.setdefault(app_id, make_entry(app_id))
            st_l = st.lower()
            if "update disabled" in st_l:
                entry["status"] = "disabled"
            entry["timestamp"] = ts
            continue


def prune_per_app(per_app, max_apps):
    """Ограничение размера per_app оставляя только max_apps новых строк"""
    if len(per_app) <= max_apps:
        return

    items = list(per_app.items())

    # сравнение по времени
    items.sort(key=lambda kv: kv[1].get("timestamp") or "", reverse=True)

    keep = dict(items[:max_apps])
    per_app.clear()
    per_app.update(keep)


def get_downloads_from_logs_incremental(library_folders, per_app, reader_state, regex, max_apps = 50):
    """Читает content_log, обновляет per_app и возвращает новые загрузки"""
    steam_path = library_folders[0] if library_folders else None
    if not steam_path:
        return []

    log_path = os.path.join(steam_path, "logs", "content_log.txt")

    new_lines = read_new_lines(log_path, reader_state)
    if new_lines:
        process_log_lines(new_lines, per_app, regex, reader_state)

    # чистка памяти
    prune_per_app(per_app, max_apps)

    result = []
    for app_id, entry in per_app.items():
        if entry["name"] is None:
            entry["name"] = get_game_name_from_manifest(app_id, library_folders) or f"Game {app_id}"

        if entry["status"] in ("downloading", "suspended", "completed", "disabled"):
            if entry["status"] == "completed" and entry.get("total") is not None:
                entry["downloaded"] = entry["total"]

            result.append(entry)

    result.sort(key=lambda e: e.get("timestamp") or "", reverse=True)
    return result


def make_entry(app_id):
    """Запись о загрузке игры"""
    return {
        "app_id": app_id,
        "name": None,
        "status": "unknown",
        "downloaded": None,
        "total": None,
        "timestamp": None
    }

    
def format_bytes(num):
    """Форматирование байтов в единицы измерения большего размера"""
    step = 1024
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if num < step:
            return f"{num:.2f} {unit}"
        num /= step


def main():
    checks = 5
    interval = 60

    library_folders = get_steam_library_folders()
    if not library_folders:
        return None
    regex = compile_log_regex()

    per_app = {}
    reader_state = {
        "offset": 0,
        "buffer": ""
    }

    for i in range(1, checks + 1):
        print(f"Проверка загрузок [{i}/{checks}]")

        downloads = get_downloads_from_logs_incremental(
            library_folders=library_folders,
            per_app=per_app,
            reader_state=reader_state,
            regex=regex,
            max_apps=50
        )

        rate_mbps = reader_state.get("rate_mbps") or 0
        print(f"Скорость: {rate_mbps:.2f} Mbps")

        if not downloads:
            print("Активных загрузок не найдено.")
        else:
            for d in downloads:
                app_id = d["app_id"]
                name = d["name"] or f"Game {app_id}"
                status = d["status"] if f"Game {app_id}" != name else "deleted"
                downloaded = d.get("downloaded") or 0
                total = d.get("total") or 0

                if total > 0:
                    progress = (downloaded / total) * 100 # процент загрузки
                    progress_str = f"{progress:.1f}%"
                else:
                    progress_str = "unknown"

                print(
                    f"{name} (AppID: {app_id}) | "
                    f"Статус: {status} | "
                    f"Процесс загрузки: {format_bytes(downloaded)} / {format_bytes(total)} ({progress_str})"
                )
        print()

        if i < checks:
            time.sleep(interval)

if __name__ == "__main__":
    main()
