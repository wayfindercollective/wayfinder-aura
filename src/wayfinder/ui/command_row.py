"""A command shown as text the user can select or copy. Aura never runs it."""

import customtkinter as ctk

from wayfinder.ui.theme import COLORS, FONT_SIZES, FONTS, RADIUS, SPACING


def build_command_row(parent, command: str):
    row = ctk.CTkFrame(parent, fg_color="transparent")

    def copy() -> None:
        row.clipboard_clear()
        row.clipboard_append(command)
        button.configure(text="Copied")

    # Packed first, so a long command never squeezes the button.
    button = ctk.CTkButton(
        row, text="Copy", width=70, height=28, corner_radius=RADIUS["xs"],
        font=(FONTS["body"][0], FONT_SIZES["small"], "bold"),
        fg_color=COLORS["accent"], hover_color=COLORS["accent_dim"],
        text_color=COLORS["bg_base"], command=copy,
    )
    button.pack(side="right", padx=(SPACING["sm"], 0))
    entry = ctk.CTkEntry(
        row, height=28, corner_radius=RADIUS["xs"], border_width=1,
        font=(FONTS["mono"][0], FONT_SIZES["small"]),
        fg_color=COLORS["bg_input"], border_color=COLORS["border"],
        text_color=COLORS["text_primary"],
    )
    entry.insert(0, command)
    entry.configure(state="readonly")
    entry.pack(side="left", fill="x", expand=True)
    return row
