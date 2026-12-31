"""SFNCustomer circuit builder, using OCP's managed inventory and form actions."""
from html import escape
from urllib.parse import urlencode


def render_builder(circuit, csrf, info, live, steps, ports, patches):
    cid = circuit["source_id"]
    name = escape(circuit["name"])
    description = escape(circuit["description"])
    number = cid.removeprefix("sfn-circuit-")
    default_pw = str(int(number) + 1000000) if number.isdecimal() else ""

    def url(kind, key, view="detail"):
        return "/admin/manage?" + escape(urlencode(dict(resource=kind, id=key, view=view)))

    def field(key, value):
        return f'<input type="hidden" name="{key}" value="{escape(value)}">'

    def form(action, label, fields="", extra=""):
        return (
            f'<form method="post" action="/admin/platform-route" class="cb-{action}" {extra}>'
            + field("csrf", csrf) + field("circuit_id", cid) + (field("action", action) if action != "append" else "")
            + fields + f'<button type="submit">{label}</button></form>'
        )

    def short(key):
        return escape(key.removeprefix("sfn-port-"))

    def port_input(label, key, value="", required=True):
        return (f'<label>{label}<input name="{key}" list="cb-ports" value="{short(value)}" '
                f'{"required" if required else ""} autocomplete="off"></label>')

    def port_info(key):
        if not key:
            return "To be assigned"
        if key not in ports:
            return "Missing port " + short(key)
        port, did, device, rid, rack = ports[key]
        return (f'<a href="{url("ports", key)}">{escape(port)}</a>'
                f'<small>Device: <a href="{url("devices", did)}">{escape(device)}</a> '
                f'Rack: <a href="{url("racks", rid)}">{escape(rack)}</a></small>')

    def actions(row, i):
        hidden = field("item_id", row["source_id"])
        kind = row.get("kind")
        result = ""
        if kind:
            fields = hidden + port_input("New Port A ID (blank keeps current)", "port_id", required=False)
            fields += port_input("New Port B ID", "other")
            if kind == "PW":
                fields += '<label>New pseudowire ID<input name="pwid" required></label>'
            result = '<details class="replace"><summary>Replace connection</summary>' + form(
                "replace", "Replace in draft", fields) + "</details>"
        elif i+1 == len(steps) or not steps[i+1].get("kind"):
            key = row["item_source_id"]
            fields = field("port_id", key) + f'<label>Port A<input disabled value="{short(key)}"></label>'
            fields += port_input("Port B ID", "other")
            for action, title in (("Patch", "Add Patch"), ("PW", "Add Pseudowire")):
                pw = f'<label>Pseudowire ID<input name="pwid" value="{default_pw}" required></label>'
                result += (f'<details class="{action}"><summary>{title}</summary>'
                           + form(action, title, fields + (pw if action == "PW" else "")) + "</details>")
        return result + form("remove", "Delete", hidden)

    def render_rows(rows, editable):
        result = ""
        for i, row in enumerate(rows):
            kind = row.get("kind", "Port")
            key = escape(row["source_id"])
            label = "Pseudowire" if kind == "PW" else kind
            code = short(row["item_source_id"]) if kind == "Port" else key
            detail = (port_info(row["item_source_id"]) if kind == "Port" else
                      f'<div>Side A &nbsp; {port_info(row["a"])}</div>'
                      f'<div>Side B &nbsp; {port_info(row["b"])}</div>')
            if kind == "PW":
                detail = "PW " + escape(row["pwid"]) + detail
            if editable:
                result += (f'<li class="draft-sort-item" draggable="true" data-key="{key}" data-item-id="{key}">'
                           '<button type="button" class="drag-handle" title="Drag to reorder" '
                           'aria-label="Drag to reorder">&#8942;&#8942;</button>')
            else:
                marker = {"Port": "P", "Patch": "/", "PW": "PW"}[kind]
                result += f'<li><b class="marker {kind}">{marker}</b>'
            result += (f'<div class="cb-info"><strong>{label}</strong> <code>{kind} #{code}</code> '
                       f'<span class="item-position">Position {1+i*10}</span><div>{detail}</div></div>')
            if editable:
                result += '<div class="cb-actions">' + actions(row, i) + '</div>'
            result += '</li>'
        return result

    choices = "".join(f'<option value="{short(k)}">{escape(v[2])} / {escape(v[0])}</option>'
                      for k, v in ports.items())
    first = steps[0].get("item_source_id", "") if steps else ""
    last = steps[-1].get("item_source_id", "") if len(steps)>1 else ""
    ends = port_input("Port A ID", "port_id", first) + port_input("Port Z ID", "other", last)
    linked = "".join(f'<p>Patch {escape(pid)} &middot; {escape(device)} / {escape(port)}'
                     f' &rarr; {escape(remote or "Unknown destination")}</p>'
                     for port, device, pid, remote in patches)
    add = '<label>Type<select name="action"><option value="append">Port</option><option value="existing_patch">Patch</option><option value="existing_pw">PW</option></select></label>'
    add += port_input("Source ID", "port_id")
    return f"""
    <div id="circuit-builder">
      <header><div><h3>Circuit Builder</h3><h2>{name}</h2>
      <p>{escape(info[0] or "—")} · SO{info[1] or "—"} · {description}</p></div>
      <a href="{url("circuits", cid, "edit")}">← Back to Circuit Detail</a></header>
      <datalist id="cb-ports">{choices}</datalist>
      <div class="cb-top">
        <article><h3>Committed Layout</h3>
        <dl><dt>Layout ID</dt><dd>{escape(circuit["circuit_layout_id"].removeprefix("sfn-layout-"))}</dd>
        <dt>Items</dt><dd>{len(live)}</dd><dt>Service</dt><dd>{escape(info[2] or "—")}</dd></dl></article>
        <article><header><div><h3>Draft Layout</h3><h4>{name}</h4><p>{description}</p></div>
        <div class="cb-actions">{form("commit","Commit Draft")}{form("discard","Discard Draft")}</div></header>
        <div class="cb-ends"><div>Port A<div>{port_info(first)}</div></div>
        <div>Port Z<div>{port_info(last)}</div></div></div>
        <details><summary>Change endpoints</summary>{form("ends","Set endpoints",ends)}</details></article>
      </div>
      <div class="cb-bottom">
        <article id="builder-queue"><header><h3>Builder Queue</h3>{form("append","Add Item",add)}</header>
        <ol id="draft-sort-list">{render_rows(steps,True) or '<li>No draft layout items found for this circuit yet.</li>'}</ol>
        {form("reorder","Reorder",'<input id="item-order" type="hidden" name="order">','id="draft-reorder-form" hidden')}
        </article>
        <article><header><h3>Committed Path</h3></header>
        <ol class="cb-path">{render_rows(live,False) or '<li>No committed circuit layout is on record for this circuit.</li>'}</ol>
        {'<aside><h3>Linked patches</h3>'+linked+'</aside>' if linked else ''}</article>
      </div>
    </div>"""
