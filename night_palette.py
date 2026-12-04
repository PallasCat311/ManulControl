from PySide6.QtGui import QColor, QPalette


def apply_night_palette(app):
    palette = QPalette()
    colors = {"Window": "#1a2420", "WindowText": "#c5e1ce", "Base": "#121a17",
              "AlternateBase": "#202c26", "Text": "#c5e1ce", "Button": "#202c26",
              "ButtonText": "#c5e1ce", "ToolTipBase": "#26332d", "ToolTipText": "#c5e1ce",
              "Highlight": "#345543", "HighlightedText": "#c5e1ce", "Light": "#45564b",
              "Midlight": "#35443b", "Mid": "#35443b", "Dark": "#121a17", "Shadow": "#0b100e",
              "Link": "#60aa99", "LinkVisited": "#8ca99a", "BrightText": "#c0e7c6",
              "PlaceholderText": "#8ca99a", "Accent": "#60aa99"}
    for role, value in colors.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(value))
    app.setPalette(palette)
