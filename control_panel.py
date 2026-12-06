"""Shared desktop window for the injector and the converter."""
import argparse
import codecs
import hashlib
import os
import queue
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import tool
import web_transfer

ROOT = Path(__file__).resolve().parent
MENU = {2:"旧版只读比较",3:"旧版全量对齐",4:"打开产出目录",5:"主站设置",6:"提交价格清单",
        7:"价格预演",8:"生成网页原生包",9:"智能准备增量",10:"校准网页导入",11:"导出原生支持文件",
        12:"首次导入校准",13:"预演二次同步",14:"执行二次同步",15:"检查定时计划",16:"生成站内导入文件",
        17:"预演全部目标",18:"同步全部目标"}


def effective_rows(saved):
    return list(saved.get("sub2api_targets", tool.DEFAULTS["sub2api_targets"]))


def target_url(row, settings):
    if row.get("base_url_setting"):
        field = row["base_url_setting"]
        return os.environ.get(field.upper()) or settings.get(field, "")
    if row.get("base_url_env"):
        return os.environ.get(row["base_url_env"], "")
    return row.get("base_url", "")


def save_target(original, name, url, key="", *, remove=False):
    name, url = name.strip(), url.strip()
    if not remove and (not name or not url or web_transfer.origin(url) != url.rstrip("/")):
        raise ValueError("请填写站名和有效的 HTTPS 站点地址，本机测试可用 HTTP。")
    def edit(saved):
        rows = effective_rows(saved)
        settings = dict(tool.DEFAULTS, **saved)
        index = rows.index(original) if original is not None else None
        if remove:
            if index is None:
                raise ValueError("请先选择要移除的站点。")
            rows.pop(index)
        else:
            if any(i != index and (r["name"].casefold() == name.casefold() or
                                   target_url(r, settings).rstrip("/") == url.rstrip("/")) for i,r in enumerate(rows)):
                raise ValueError("站名或地址已存在。")
            row = dict(original or {}, name=name)
            prior_url = target_url(row, settings)
            if url.rstrip("/") != prior_url.rstrip("/"):
                if prior_url and not key:
                    raise ValueError("更换管理站地址时请同时填写新站的管理密钥。")
                if "base_url_setting" in row:
                    saved[row["base_url_setting"]] = url.rstrip("/")
                else:
                    row.pop("base_url_env",None)
                    row["base_url"] = url.rstrip("/")
            if key:
                if any(k in row for k in ("admin_key_env","admin_key_file")):
                    raise ValueError("该站从环境变量或私有文件读取密钥，请在对应来源更新。")
                field = row.get("admin_key_setting") or "sub2api_site_"+hashlib.sha256(url.encode()).hexdigest()[:16]+"_admin_key"
                row["admin_key_setting"] = field
                saved[field] = key
            elif not original:
                raise ValueError("新增站点需要管理密钥。")
            if index is None:
                rows.append(row)
            else:
                rows[index] = row
        if not rows:
            raise ValueError("请至少保留一个目标站点。")
        saved["sub2api_targets"] = rows
        return saved
    return tool.update_saved_settings(edit)


def injector_dir(explicit=None):
    settings = tool.load_settings()
    candidates = [explicit, os.environ.get("CPA_INJECTOR_HOME"), settings.get("injector_dir"),
                  ROOT.parent/"cpa-injector",ROOT.parent.parent/"cpa-injector"]
    for value in candidates:
        if value:
            path = (ROOT/Path(value).expanduser()).resolve()
            if (path/"cpa_gui.py").is_file() and (path/"cpa_account_injector.py").is_file():
                return path
    return None


class Targets(ttk.Frame):
    def __init__(self, master):
        super().__init__(master, padding=16)
        self.tree = ttk.Treeview(self, columns=("name","url","key"), show="headings",height=9,selectmode="browse")
        for k,title,w in (("name","站名",150),("url","管理网址",420),("key","凭据来源",220)):
            self.tree.heading(k,text=title); self.tree.column(k,width=w)
        self.tree.pack(fill="both",expand=True)
        bar = ttk.Frame(self); bar.pack(fill="x",pady=8)
        for text,fn in (("新增站点",lambda:self.edit(None)),("编辑",lambda:self.edit(self.selected())),
                        ("移除",self.remove),("刷新",self.reload)):
            ttk.Button(bar,text=text,command=fn).pack(side="left",padx=(0,6))
        self.tree.bind("<Double-1>",lambda _: self.edit(self.selected()))
        self.reload()

    def reload(self):
        settings = tool.load_settings()
        self.rows = effective_rows(settings)
        self.tree.delete(*self.tree.get_children())
        for i,row in enumerate(self.rows):
            kind = "环境变量" if row.get("admin_key_env") else "私有文件" if row.get("admin_key_file") else (
                   "本机配置" if settings.get(row.get("admin_key_setting")) else "待配置")
            self.tree.insert("","end",iid=str(i),values=(row["name"],target_url(row,settings),kind))

    def selected(self):
        chosen = self.tree.selection()
        return self.rows[int(chosen[0])] if chosen else None

    def edit(self, row):
        box=tk.Toplevel(self); box.title("编辑目标站" if row else "新增目标站");box.transient(self.winfo_toplevel())
        box.grab_set()
        inputs=[]
        for i,(label,value) in enumerate((("站名",(row or {}).get("name","")),("管理网址",target_url(row or {},tool.load_settings())),
                                          ("新管理密钥（留空保留）",""))):
            ttk.Label(box,text=label).grid(row=i,column=0,padx=12,pady=6,sticky="w")
            entry=ttk.Entry(box,width=42,show="*" if i==2 else "")
            entry.insert(0,value);entry.grid(row=i,column=1,padx=12,pady=6);inputs.append(entry)
        def save():
            try:
                save_target(row,*(e.get() for e in inputs))
            except Exception as exc:
                messagebox.showerror("无法保存",str(exc),parent=box);return
            box.destroy();self.reload()
        ttk.Button(box,text="保存",command=save).grid(row=3,column=1,sticky="e",padx=12,pady=10)
        inputs[0].focus_set()

    def remove(self):
        row=self.selected()
        if row and messagebox.askyesno("移除目标站","从本机列表移除 "+row["name"]+"？",parent=self):
            try: save_target(row,"","",remove=True)
            except ValueError as exc: messagebox.showerror("无法移除",str(exc),parent=self)
            self.reload()


class Operations(ttk.Frame):
    def __init__(self, master):
        super().__init__(master,padding=12)
        self.proc=None; self.events=queue.Queue()
        bar=ttk.Frame(self);bar.pack(fill="x")
        self.action=ttk.Combobox(bar,state="readonly",width=30,values=[f"{k}  {v}" for k,v in MENU.items()])
        self.action.set("16  "+MENU[16]);self.action.pack(side="left")
        ttk.Button(bar,text="运行",command=self.run_selected).pack(side="left",padx=5)
        self.mass_delete=tk.BooleanVar(value=False)
        self.mass_option=ttk.Checkbutton(bar,text="确认批量清理",variable=self.mass_delete)
        self.action.bind("<<ComboboxSelected>>",self.select_action)
        ttk.Button(bar,text="全部管理菜单",command=lambda:self.start("tool.py")).pack(side="left",padx=5)
        ttk.Button(bar,text="网页导入与迁移",command=self.transfer).pack(side="left",padx=5)
        ttk.Button(bar,text="查看模型映射",command=self.show_models).pack(side="left",padx=5)
        self.console=tk.Text(self,wrap="word",state="disabled",background="#fafbfc",font=("Consolas",10))
        self.console.pack(fill="both",expand=True,pady=8)
        bottom=ttk.Frame(self);bottom.pack(fill="x")
        self.answer=ttk.Entry(bottom); self.answer.pack(side="left",fill="x",expand=True)
        self.answer.bind("<Return>",lambda _:self.send())
        ttk.Button(bottom,text="发送答复",command=self.send).pack(side="left",padx=4)
        self.after(75,self.drain)

    def select_action(self, _event=None):
        self.mass_delete.set(False)
        if self.action.get().split()[0] == "18":
            self.mass_option.pack(side="left",padx=5)
        else:
            self.mass_option.pack_forget()

    def run_selected(self):
        choice=self.action.get().split()[0]
        flags=("--allow-mass-delete",) if choice == "18" and self.mass_delete.get() else ()
        self.mass_delete.set(False)
        self.start("run.py",choice,*flags)

    def show_models(self):
        config = tool.project_path(tool.load_settings().get("config_path") or tool.CONFIG_YAML)
        self.start("build_sub2api_release.py",None,"--direct","--config",config,"--show-models")

    def transfer(self):
        import service_panel
        try: url=service_panel.workbench_url()
        except Exception as exc:
            messagebox.showerror("网页导入",str(exc),parent=self);return
        webbrowser.open(url)

    def start(self, script, choice=None, *arguments):
        if self.proc and self.proc.poll() is None:
            messagebox.showinfo("操作进行中","请先完成当前操作。",parent=self);return
        exe=Path(sys.executable)
        if exe.name.lower()=="pythonw.exe": exe=exe.with_name("python.exe")
        proc=subprocess.Popen([str(exe),"-u",str(ROOT/script),*arguments],cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,env=dict(os.environ,PYTHONUTF8="1",PYTHONIOENCODING="utf-8"),
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self.proc=proc
        if choice: self.write_input(choice)
        def read():
            decoder=codecs.getincrementaldecoder("utf8")("replace")
            try:
                while chunk:=os.read(proc.stdout.fileno(),8192):
                    self.events.put(decoder.decode(chunk))
                self.events.put(decoder.decode(b"",final=True))
            finally:
                proc.stdout.close();proc.wait();proc.stdin.close()
                self.events.put(f"\n退出码 {proc.returncode}\n")
        threading.Thread(target=read,daemon=True).start()

    def write_input(self,value):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write((value+"\n").encode("utf8"));self.proc.stdin.flush()
            except (ValueError,OSError): pass

    def send(self):
        self.write_input(self.answer.get());self.answer.delete(0,"end")

    def drain(self):
        while not self.events.empty():
            self.console.configure(state="normal");self.console.insert("end",self.events.get_nowait())
            self.console.see("end");self.console.configure(state="disabled")
        self.after(75,self.drain)


def create_app(directory):
    sys.path.insert(0,str(directory))
    import cpa_gui
    app=cpa_gui.App(embedded=True)
    app.title("CPA / Sub2API 统一管理")
    app.targets_tab=Targets(app.nb);app.nb.add(app.targets_tab,text="目标站管理")
    app.operations_tab=Operations(app.nb);app.nb.add(app.operations_tab,text="转换与同步")
    def close():
        proc=app.operations_tab.proc
        if proc and proc.poll() is None:
            messagebox.showinfo("操作进行中","请在转换页完成当前操作或退出菜单。",parent=app);return
        app.destroy()
    app.protocol("WM_DELETE_WINDOW",close)
    return app


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--injector-dir")
    opts=parser.parse_args()
    directory=injector_dir(opts.injector_dir)
    if directory is None:
        window=tk.Tk();window.withdraw()
        selected=filedialog.askdirectory(parent=window,title="选择含 cpa_gui.py 的注入器目录")
        window.destroy()
        if not selected: return
        directory=injector_dir(selected)
        if directory is None:
            raise SystemExit("所选目录缺少注入器源码")
    try: stored=os.path.relpath(directory,ROOT)
    except ValueError: stored=str(directory)
    if tool.load_settings().get("injector_dir")!=stored:
        tool.update_saved_settings(lambda s:dict(s,injector_dir=stored))
    create_app(directory).mainloop()


if __name__ == "__main__":
    main()
