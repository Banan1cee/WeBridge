"""Read the current window's chat controls. No focus changes or cached UIA objects."""

SESSION_CLASSES = ('mmui::ChatSessionList', 'mmui::ChatSessionCell')


def control_kind(control):
    if control.ClassName in SESSION_CLASSES:
        return 'sessions'
    parts = (control.AutomationId or '').casefold().split('.')
    if 'chat_input_field' in parts and control.ControlTypeName == 'EditControl':
        return 'editor'
    if 'session_list' in parts and control.ControlTypeName in ('ListControl', 'TableControl', 'DataGridControl'):
        return 'sessions'
    return ''


def read_controls(root, *, editor_only=False):
    """Find even deep, dotted IDs without walking every message over COM.

    Only the matched root is queried. A second chat editor is ambiguous, even
    if one uses the short ID. Never infer a composer from the first edit box.
    """
    import uiautomation as auto
    from uiautomation.uiautomation import _AutomationClient

    client = _AutomationClient.instance().IUIAutomation
    prop = client.CreatePropertyCondition
    pid = root.ProcessId
    if not pid:
        return None, False
    types = auto.PropertyId.ControlTypeProperty
    condition = prop(types, auto.ControlType.EditControl)
    if not editor_only:
        for extra in (prop(types, auto.ControlType.ListControl),
                      prop(types, auto.ControlType.TableControl),
                      prop(types, auto.ControlType.DataGridControl),
                      prop(auto.PropertyId.ClassNameProperty, SESSION_CLASSES[0]),
                      prop(auto.PropertyId.AutomationIdProperty, 'session_list')):
            condition = client.CreateOrCondition(condition, extra)
    found = root.Element.FindAll(4, condition)  # TreeScope_Descendants
    count = found.Length
    if count > 96:
        return None, False
    editor, sessions, ambiguous = None, False, False
    for index in range(count):
        control = auto.Control.CreateControlFromElement(found.GetElement(index))
        if not control or control.ProcessId != pid:
            continue
        kind = control_kind(control)
        if kind == 'editor':
            ambiguous |= editor is not None
            editor = control
        elif kind == 'sessions':
            sessions = True
    if not editor_only and editor is None and not sessions:
        # Some window layouts expose a row without its parent list. Only one
        # row is needed as evidence. Do not collect the whole conversation list.
        row = root.Element.FindFirst(4, prop(auto.PropertyId.ClassNameProperty, SESSION_CLASSES[1]))
        if row:
            cell = auto.Control.CreateControlFromElement(row)
            sessions = bool(cell and cell.ProcessId == pid and cell.ClassName == SESSION_CLASSES[1])
    return (None if ambiguous else editor), sessions
