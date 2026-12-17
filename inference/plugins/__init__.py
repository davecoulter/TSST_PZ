"""The registry of calculations this image can run (#95): name -> 'module:Class'. Plug-ins are imported
only when loaded, so the runner itself needs none of their dependencies (no PyTorch in the runner), and a
second image with different dependencies can ship the same runner with other plug-ins."""
import importlib

REGISTRY = {
    'seldon': 'plugins.seldon:SeldonPlugin',
}


def load(names):
    """{name: loaded plug-in} for the given calculation names; unknown names are an error."""
    unknown = sorted(set(names) - set(REGISTRY))
    if unknown:
        raise ValueError('No plug-in for %s (this image has: %s)' % (', '.join(unknown), ', '.join(sorted(REGISTRY))))
    loaded = {}
    for name in names:
        module_name, class_name = REGISTRY[name].split(':')
        plugin = getattr(importlib.import_module(module_name), class_name)()
        plugin.load()
        loaded[name] = plugin
    return loaded
