"""Private first-run desktop wizard; never expose account bootstrap over HTTP."""

from __future__ import annotations

import os
from pathlib import Path


def ensure_first_account() -> bool:
    from app.services.user_store import needs_first_account

    if not needs_first_account():
        return True
    # The desktop keeps waiting while its launcher owns a setup window.
    ready = os.environ.get("LENS_DESKTOP_READY_FILE")
    marker = Path(ready + ".setup") if ready else None
    if marker:
        marker.write_text("Initial administrator setup", encoding="utf-8")
    try:
        return show_account_setup()
    finally:
        if marker:
            marker.unlink(missing_ok=True)


def show_account_setup() -> bool:
    import tkinter as tk
    from tkinter import messagebox, ttk

    from app.services.user_store import provision_first_administrator

    window = tk.Tk()
    window.title("BV 4CAM | Welcome")
    window.geometry("620x470")
    window.resizable(False, False)
    window.attributes("-topmost", True)
    frame = ttk.Frame(window, padding=28)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    ttk.Label(frame, text="Set up your workstation", font=("Arial", 19, "bold")).grid(row=0, column=0, sticky="w", pady=(0, 12))
    ttk.Label(frame, text="Create your first administrator account. You can add Operator and Tester accounts after signing in.", wraplength=550).grid(row=1, column=0, sticky="w", pady=(0, 16))
    username = tk.StringVar(value="admin")
    password = tk.StringVar()
    confirmation = tk.StringVar()
    for row, label, variable, secret in ((2, "Administrator username", username, False), (4, "Password", password, True), (6, "Confirm password", confirmation, True)):
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=(8, 4))
        ttk.Entry(frame, textvariable=variable, show="•" if secret else "").grid(row=row + 1, column=0, sticky="ew", ipady=5)
    ttk.Label(frame, text="8–128 characters · uppercase · lowercase · number · special symbol", wraplength=550).grid(row=8, column=0, sticky="w", pady=12)
    accepted = False

    def create():
        nonlocal accepted
        if password.get() != confirmation.get():
            messagebox.showerror("Check password", "Passwords do not match.", parent=window)
            return
        try:
            provision_first_administrator(username.get(), password.get())
        except (ValueError, OSError) as error:
            messagebox.showerror("Account setup", str(error), parent=window)
            return
        accepted = True
        window.destroy()

    buttons = ttk.Frame(frame)
    buttons.grid(row=9, column=0, sticky="e", pady=8)
    ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="left", padx=8)
    ttk.Button(buttons, text="Create administrator", command=create).pack(side="left")
    window.mainloop()
    return accepted
