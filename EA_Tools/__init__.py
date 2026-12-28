def classFactory(iface):
    from .tools import ToolsPlugin
    return ToolsPlugin(iface)
