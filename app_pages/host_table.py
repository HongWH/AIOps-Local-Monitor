"""可點兩下的主機清單（Streamlit 自訂元件 v2）：單擊標示列，點兩下回傳該列的主機名稱。"""
from collections.abc import Callable

import streamlit as st

_HTML = '<div class="wrap"><table><thead></thead><tbody></tbody></table></div>'
_CSS = """
.wrap { max-height: 420px; overflow: auto; border: 1px solid var(--st-border-color); border-radius: var(--st-base-radius);
        font-family: var(--st-font); color: var(--st-text-color); }
table { width: 100%; border-collapse: collapse; font-size: 0.875rem; }
th { position: sticky; top: 0; text-align: left; padding: 8px 10px; font-weight: 600;
     background: var(--st-secondary-background-color); border-bottom: 1px solid var(--st-border-color); }
td { padding: 7px 10px; border-bottom: 1px solid var(--st-border-color); vertical-align: top; }
tbody tr { cursor: pointer; user-select: none; }
tbody tr:hover { background: var(--st-secondary-background-color); }
tbody tr.sel { outline: 2px solid var(--st-primary-color); outline-offset: -2px; }
td.state { font-weight: 600; white-space: nowrap; }
"""
_JS = """
export default function (component) {
  const { data, parentElement, setTriggerValue } = component
  const head = parentElement.querySelector("thead")
  const body = parentElement.querySelector("tbody")
  head.replaceChildren()
  const hr = document.createElement("tr")
  data.columns.forEach((c) => { const th = document.createElement("th"); th.textContent = c; hr.append(th) })
  head.append(hr)
  body.replaceChildren()
  data.rows.forEach((row) => {
    const tr = document.createElement("tr")
    tr.title = "點兩下開啟詳細狀態"
    data.columns.forEach((c) => {
      const td = document.createElement("td")
      td.textContent = row[c] ?? ""
      if (c === data.color_column) { td.className = "state"; td.style.color = row.__color }
      tr.append(td)
    })
    tr.onclick = () => {
      body.querySelectorAll("tr.sel").forEach((x) => x.classList.remove("sel"))
      tr.classList.add("sel")
    }
    tr.ondblclick = () => setTriggerValue("open", row[data.key_column])
    body.append(tr)
  })
}
"""
_COMPONENT = st.components.v2.component("oncall_host_table", html=_HTML, css=_CSS, js=_JS)


def host_table(rows: list[dict], *, key_column: str, color_column: str, colors: dict[str, str], key: str,
               on_open: Callable[[str], None]) -> None:
    """顯示清單；使用者在某列點兩下時呼叫 on_open(該列 key_column 的值)。"""
    def handle() -> None:
        host = st.session_state[key].open
        if host:
            on_open(host)

    data_rows = [{**r, "__color": colors.get(r[color_column], "inherit")} for r in rows]
    _COMPONENT(data={"columns": list(rows[0]), "rows": data_rows, "key_column": key_column,
                     "color_column": color_column}, key=key, on_open_change=handle)
