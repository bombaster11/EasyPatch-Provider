#!/usr/bin/env python3
"""EasyPatch Provider — Windows GUI, Python standard library only."""
from __future__ import annotations
import json, os, shutil, stat, sys, tempfile, zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

APP_DIR = Path(__file__).resolve().parent
SETTINGS_FILE = APP_DIR / "settings.json"
BACKUP_DIR = APP_DIR / "backups"
APP_NAME = "EasyPatch Provider"
MAX_TOTAL_SIZE = 2 * 1024 * 1024 * 1024
MAX_FILE_SIZE = 512 * 1024 * 1024


def load_settings():
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        root = Path(data.get("project_root", "")).expanduser()
        if root.is_dir(): return root.resolve()
    except (OSError, ValueError, TypeError): pass
    return None


def save_settings(root: Path):
    SETTINGS_FILE.write_text(json.dumps({"project_root": str(root.resolve())}, ensure_ascii=False, indent=2), encoding="utf-8")


def safe_entries(zf):
    result, seen, total = [], set(), 0
    for info in zf.infolist():
        raw = info.filename
        if not raw or raw.endswith("/"): continue
        p = PurePosixPath(raw.replace("\\", "/"))
        if p.is_absolute() or not p.parts or any(x in ("", ".", "..") for x in p.parts) or ":" in p.parts[0]:
            raise ValueError(f"Недопустимый путь в ZIP: {raw}")
        mode = (info.external_attr >> 16) & 0xFFFF
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG): raise ValueError(f"Ссылки и специальные файлы запрещены: {raw}")
        if info.flag_bits & 1: raise ValueError(f"Зашифрованный файл не поддерживается: {raw}")
        key = str(p).casefold()
        if key in seen: raise ValueError(f"Повторяющийся путь в ZIP: {raw}")
        seen.add(key)
        if info.file_size > MAX_FILE_SIZE: raise ValueError(f"Файл превышает лимит 512 МБ: {raw}")
        total += info.file_size
        if total > MAX_TOTAL_SIZE: raise ValueError("Распакованный размер ZIP превышает 2 ГБ.")
        result.append((info, Path(*p.parts)))
    if not result: raise ValueError("В ZIP нет файлов.")
    return result


def inside(path: Path, parent: Path) -> bool:
    try: path.resolve().relative_to(parent.resolve()); return True
    except (ValueError, OSError): return False


def safe_target(root: Path, rel: Path) -> Path:
    target = (root / rel).resolve()
    if not inside(target, root): raise ValueError(f"Путь выходит за пределы проекта: {rel}")
    return target


def collect_project_files(root: Path):
    """Index real project files; prune manager folder, backups and symlink dirs."""
    index = {}
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        cur = Path(current)
        keep = []
        for name in dirs:
            child = cur / name
            if child.is_symlink(): continue
            if inside(child, APP_DIR): continue
            keep.append(name)
        dirs[:] = keep
        for name in files:
            f = cur / name
            try:
                if f.is_symlink() or not f.is_file() or inside(f, APP_DIR): continue
                index.setdefault(name.casefold(), []).append(f.resolve())
            except OSError: continue
    return index


def make_plan(root: Path, entries):
    # Strip one wrapper directory only if every ZIP file is under the selected project's own folder name.
    paths = [rel for _, rel in entries]
    wrapper = None
    if paths and all(len(p.parts) > 1 for p in paths):
        first = {p.parts[0].casefold() for p in paths}
        if len(first) == 1 and next(iter(first)) == root.name.casefold(): wrapper = paths[0].parts[0]
    index = collect_project_files(root)
    plan = []
    used = set()
    for info, original in entries:
        rel = Path(*original.parts[1:]) if wrapper else original
        if not rel.parts: raise ValueError(f"Пустой путь после обработки ZIP: {original}")
        exact = safe_target(root, rel)
        # Never allow a patch archive to overwrite the manager itself.
        if inside(exact, APP_DIR): raise ValueError(f"ZIP пытается изменить сам PATCH MANAGER: {rel}")
        if exact.exists() and not exact.is_file(): raise ValueError(f"Целевой путь не является файлом: {rel}")
        if exact.is_file():
            target, action, candidates = exact, "Заменить — точный путь", []
        else:
            matches = [p for p in index.get(rel.name.casefold(), []) if not inside(p, APP_DIR)]
            if len(matches) == 1:
                target, action, candidates = matches[0], "Заменить — совпало имя", []
            elif len(matches) > 1:
                target, action, candidates = None, "НУЖЕН ВЫБОР", matches
            else:
                target, action, candidates = exact, "Создать новый", []
        key = str(target).casefold() if target else None
        if key and key in used: raise ValueError(f"Несколько файлов ZIP направлены в один путь: {target}")
        if key: used.add(key)
        plan.append({"info": info, "zip_path": original.as_posix(), "relative": rel,
                     "target": target, "action": action, "candidates": candidates})
    return plan


class Manager:
    def __init__(self, master):
        self.master = master
        master.title(APP_NAME); master.geometry("1080x650"); master.minsize(820, 500)
        self.root = load_settings(); self.zip_path = None; self.plan = []
        self.build(); self.refresh_root()
        if self.root is None: master.after(200, self.choose_root)

    def build(self):
        f = ttk.Frame(self.master, padding=12); f.pack(fill="both", expand=True)
        ttk.Label(f, text="Корневая папка проекта", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        r = ttk.Frame(f); r.pack(fill="x", pady=(4, 10))
        self.root_label = ttk.Label(r, text="Не выбрана"); self.root_label.pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="Выбрать / изменить", command=self.choose_root).pack(side="right")
        ttk.Separator(f).pack(fill="x", pady=5)
        ttk.Label(f, text="ZIP обновления", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(7, 4))
        r = ttk.Frame(f); r.pack(fill="x")
        self.zip_label = ttk.Label(r, text="Архив не выбран"); self.zip_label.pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="Выбрать ZIP", command=self.choose_zip).pack(side="right")
        ttk.Label(f, text="Предварительный просмотр назначения", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(12, 4))
        tf = ttk.Frame(f); tf.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tf, columns=("action", "target"), show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="Файл в ZIP"); self.tree.heading("action", text="Действие")
        self.tree.heading("target", text="Фактический путь в проекте")
        self.tree.column("#0", width=260); self.tree.column("action", width=175); self.tree.column("target", width=560)
        sy = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview); self.tree.configure(yscrollcommand=sy.set)
        self.tree.pack(side="left", fill="both", expand=True); sy.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda e: self.choose_match())
        self.status = tk.StringVar(value="Выберите ZIP для предварительного просмотра.")
        ttk.Label(f, textvariable=self.status).pack(anchor="w", pady=(8, 4))
        b = ttk.Frame(f); b.pack(fill="x")
        ttk.Button(b, text="Выбрать путь для неоднозначного файла", command=self.choose_match).pack(side="left")
        ttk.Button(b, text="Применить обновление", command=self.apply).pack(side="left", padx=8)
        ttk.Button(b, text="Отменить последнее обновление", command=self.undo).pack(side="left")
        ttk.Button(b, text="Закрыть", command=self.master.destroy).pack(side="right")

    def refresh_root(self): self.root_label.configure(text=str(self.root) if self.root else "Не выбрана")

    def choose_root(self):
        chosen = filedialog.askdirectory(title="Выберите корневую папку COURIER 3D")
        if chosen:
            self.root = Path(chosen).resolve(); save_settings(self.root); self.refresh_root()
            if self.zip_path: self.load_zip(self.zip_path)

    def choose_zip(self):
        chosen = filedialog.askopenfilename(title="Выберите ZIP обновления", filetypes=[("ZIP", "*.zip")])
        if chosen: self.load_zip(Path(chosen))

    def load_zip(self, path):
        try:
            if not self.root or not self.root.is_dir(): raise ValueError("Сначала выберите корневую папку проекта.")
            with zipfile.ZipFile(path) as zf: entries = safe_entries(zf)
            self.plan = make_plan(self.root, entries); self.zip_path = path.resolve()
            self.zip_label.configure(text=str(self.zip_path))
            self.render_plan()
        except Exception as e:
            self.plan = []; self.zip_path = None
            messagebox.showerror(APP_NAME, f"Не удалось подготовить обновление:\n\n{e}")

    def render_plan(self):
        self.tree.delete(*self.tree.get_children())
        counts = {"replace": 0, "new": 0, "choose": 0}
        for i, item in enumerate(self.plan):
            target = str(item["target"].relative_to(self.root)) if item["target"] else f"Кандидатов: {len(item['candidates'])}"
            self.tree.insert("", "end", iid=str(i), text=item["zip_path"], values=(item["action"], target))
            if item["target"] and item["action"].startswith("Заменить"): counts["replace"] += 1
            elif item["target"]: counts["new"] += 1
            else: counts["choose"] += 1
        self.status.set(f"Всего: {len(self.plan)} | заменить: {counts['replace']} | создать: {counts['new']} | требуют выбора: {counts['choose']}")

    def choose_match(self):
        selected = self.tree.selection()
        if not selected: messagebox.showinfo(APP_NAME, "Выберите строку файла в таблице."); return
        item = self.plan[int(selected[0])]
        if not item["candidates"]: messagebox.showinfo(APP_NAME, "Для этого файла выбор пути не требуется."); return
        win = tk.Toplevel(self.master); win.title("Выбор файла для замены"); win.geometry("700x360"); win.transient(self.master); win.grab_set()
        ttk.Label(win, text=f"В проекте найдено несколько файлов «{item['relative'].name}». Выберите нужный:", wraplength=660).pack(anchor="w", padx=12, pady=10)
        lb = tk.Listbox(win, height=10); lb.pack(fill="both", expand=True, padx=12)
        for candidate in item["candidates"]: lb.insert("end", candidate.relative_to(self.root).as_posix())
        def accept():
            sel = lb.curselection()
            if not sel: messagebox.showwarning(APP_NAME, "Выберите один путь."); return
            item["target"] = item["candidates"][sel[0]]; item["action"] = "Заменить — выбран вручную"; item["candidates"] = []
            win.destroy(); self.render_plan()
        ttk.Button(win, text="Использовать выбранный файл", command=accept).pack(pady=10)

    def test_write_access(self, target):
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)
        probe = None
        try:
            fd, name = tempfile.mkstemp(prefix=".courier_patch_check_", dir=str(parent))
            os.close(fd); probe = Path(name)
        except OSError as e:
            raise PermissionError(f"Нет права создавать файлы в папке:\n{parent}\n\n{e}")
        finally:
            if probe:
                try: probe.unlink()
                except OSError: pass
        if target.exists():
            try:
                if not (target.stat().st_mode & stat.S_IWRITE):
                    raise PermissionError(f"Файл помечен как доступный только для чтения:\n{target}")
                with target.open("rb"): pass
            except PermissionError:
                raise PermissionError(f"Нет доступа к файлу или он заблокирован другой программой:\n{target}\n\nЗакройте приложение, использующее файл, и проверьте разрешения Windows.")

    def apply(self):
        if not self.zip_path or not self.plan: messagebox.showwarning(APP_NAME, "Сначала выберите ZIP."); return
        unresolved = [x for x in self.plan if not x["target"]]
        if unresolved:
            messagebox.showwarning(APP_NAME, f"Осталось файлов с неоднозначным совпадением: {len(unresolved)}. Выберите для каждого путь перед установкой."); return
        replace_n = sum(x["target"].exists() for x in self.plan); new_n = len(self.plan) - replace_n
        if not messagebox.askyesno(APP_NAME, f"Применить обновление?\n\nЗаменить: {replace_n}\nСоздать: {new_n}\n\nБудут созданы резервные копии."):
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = BACKUP_DIR / stamp
        manifest = {"created_at": datetime.now().isoformat(timespec="seconds"), "archive": self.zip_path.name,
                    "project_root": str(self.root), "files": [], "status": "in_progress"}
        try:
            with zipfile.ZipFile(self.zip_path) as zf:
                fresh = make_plan(self.root, safe_entries(zf))
                # Preserve explicit choices made in the preview when rebuilding the plan.
                chosen = {x["zip_path"]: x["target"] for x in self.plan if x["target"] is not None}
                for item in fresh:
                    selected_target = chosen.get(item["zip_path"])
                    if selected_target is not None:
                        selected_target = safe_target(self.root, selected_target.relative_to(self.root))
                        if inside(selected_target, APP_DIR):
                            raise ValueError(f"Выбран путь внутри PATCH MANAGER: {selected_target}")
                        item["target"] = selected_target
                        item["action"] = "Заменить — выбранный путь"
                        item["candidates"] = []
                if any(not x["target"] for x in fresh): raise ValueError("После повторной проверки остались неоднозначные совпадения. Проверьте выбор путей.")
                staged = [(x, zf.read(x["info"])) for x in fresh]
            # Preflight all destinations before creating backups or changing project files.
            for item, payload in staged:
                target = item["target"]
                if inside(target, APP_DIR): raise ValueError(f"Запрещена запись в папку PATCH MANAGER: {target}")
                self.test_write_access(target)
            BACKUP_DIR.mkdir(parents=True, exist_ok=True); backup.mkdir(parents=True, exist_ok=False)
            with tempfile.TemporaryDirectory(prefix="courier_patch_stage_") as td:
                staged_files = []
                for i, (item, payload) in enumerate(staged):
                    stage = Path(td) / f"{i}.payload"; stage.write_bytes(payload); staged_files.append((item, stage))
                for item, stage in staged_files:
                    target, rel = item["target"], item["target"].relative_to(self.root)
                    existed = target.is_file()
                    record = {"path": rel.as_posix(), "existed": existed}
                    if existed:
                        backup_file = backup / "files" / rel; backup_file.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(target, backup_file)
                    manifest["files"].append(record)
                (backup / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                applied = []
                try:
                    for item, stage in staged_files:
                        target = item["target"]; target.parent.mkdir(parents=True, exist_ok=True)
                        temp_target = target.with_name(target.name + ".courier_patch_tmp")
                        try:
                            shutil.copyfile(stage, temp_target)
                            if target.exists():
                                # Сохраняем атрибуты исходного файла, но не его старое время изменения.
                                shutil.copystat(target, temp_target)
                                current_stat = temp_target.stat()
                                os.utime(temp_target, (current_stat.st_atime, datetime.now().timestamp()))
                            os.replace(temp_target, target)
                            applied.append(item)
                        finally:
                            try:
                                if temp_target.exists(): temp_target.unlink()
                            except OSError: pass
                except Exception:
                    for item in reversed(applied):
                        target = item["target"]; rel = target.relative_to(self.root); rec = next(x for x in manifest["files"] if x["path"] == rel.as_posix())
                        saved = backup / "files" / rel
                        if rec["existed"] and saved.is_file(): shutil.copy2(saved, target)
                        elif target.exists(): target.unlink()
                    raise
            manifest["status"] = "applied"
            (backup / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            messagebox.showinfo(APP_NAME, f"Обновление применено.\n\nЗаменено: {replace_n}\nСоздано: {new_n}\n\nРезервная копия:\n{backup}")
            self.status.set(f"Готово: заменено {replace_n}, создано {new_n}.")
        except Exception as e:
            messagebox.showerror(APP_NAME, f"Не удалось применить обновление:\n\n{e}\n\nЕсли файл занят, закройте COURIER 3D и повторите попытку. Старую версию менеджера удалять не нужно.")

    def undo(self):
        if not BACKUP_DIR.is_dir(): messagebox.showinfo(APP_NAME, "Резервные копии не найдены."); return
        candidates = []
        for folder in BACKUP_DIR.iterdir():
            mf = folder / "manifest.json"
            if folder.is_dir() and mf.is_file():
                try:
                    data = json.loads(mf.read_text(encoding="utf-8"))
                    if data.get("status") == "applied": candidates.append((folder, data))
                except (OSError, ValueError): pass
        if not candidates: messagebox.showinfo(APP_NAME, "Нет применённых обновлений для отмены."); return
        folder, data = max(candidates, key=lambda x: x[0].name)
        root = Path(data["project_root"]).resolve()
        if not self.root or self.root.resolve() != root: messagebox.showerror(APP_NAME, "Резервная копия относится к другой папке проекта."); return
        if not messagebox.askyesno(APP_NAME, f"Отменить обновление {data.get('archive')}? Будет восстановлено файлов: {len(data['files'])}."): return
        try:
            # Preflight before rollback.
            for rec in data["files"]:
                target = safe_target(root, Path(*PurePosixPath(rec["path"]).parts))
                self.test_write_access(target)
            for rec in reversed(data["files"]):
                rel = Path(*PurePosixPath(rec["path"]).parts); target = safe_target(root, rel)
                if rec["existed"]:
                    saved = folder / "files" / rel
                    if not saved.is_file(): raise ValueError(f"Не найдена резервная копия: {rel}")
                    target.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(saved, target)
                elif target.is_file(): target.unlink()
                elif target.exists(): raise ValueError(f"Путь занят папкой: {rel}")
            data["status"] = "undone"
            (folder / "manifest.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            messagebox.showinfo(APP_NAME, "Последнее обновление отменено."); self.status.set("Последнее обновление отменено.")
        except Exception as e: messagebox.showerror(APP_NAME, f"Не удалось отменить обновление:\n\n{e}")


def main():
    root = tk.Tk(); app = Manager(root)
    if len(sys.argv) > 1:
        candidate = Path(sys.argv[1].strip('"'))
        if candidate.is_file() and candidate.suffix.lower() == ".zip": root.after(350, lambda: app.load_zip(candidate))
    root.mainloop()

if __name__ == "__main__": main()
