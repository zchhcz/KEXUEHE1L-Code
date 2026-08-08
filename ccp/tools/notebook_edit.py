"""NotebookEdit 工具。对应原版 packages/builtin-tools/src/tools/NotebookEditTool/。

替换/插入/删除 Jupyter notebook(.ipynb)的单个 cell。
- cell_id 优先匹配 cell.id,否则按 cell-N 数值索引
- replace 模式重置 code cell 的 execution_count/outputs
- insert 插入到指定 cell 之后(无 cell_id 则插到开头)
- nbformat>=4.5 才生成 id 字段
"""

from __future__ import annotations

import json
import os
import random
import string

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import NOTEBOOK_EDIT_TOOL_NAME
from ccp.tools.common import read_cwd

IPYNB_INDENT = 1


class NotebookEditInput(BaseModel):
    notebook_path: str = Field(..., description="The absolute path to the Jupyter notebook file to edit (must be absolute, not relative)")
    cell_id: str | None = Field(None, description="The ID of the cell to edit. When inserting a new cell, the new cell will be inserted after the cell with this ID, or at the beginning if not specified.")
    new_source: str = Field(..., description="The new source for the cell")
    cell_type: str | None = Field(None, description="The type of the cell (code or markdown). If not specified, it defaults to the current cell type. If using edit_mode=insert, this is required.")
    edit_mode: str | None = Field(None, description="The type of edit to make (replace, insert, delete). Defaults to replace.")


_NOTEBOOK_PROMPT = (
    "Completely replaces the contents of a specific cell in a Jupyter notebook (.ipynb file) with new source. "
    "Jupyter notebooks are interactive documents that combine code, text, and visualizations, commonly used for "
    "data analysis and scientific computing. The notebook_path parameter must be an absolute path, not a relative "
    "path. The cell_number is 0-indexed. Use edit_mode=insert to add a new cell at the index specified by "
    "cell_number. Use edit_mode=delete to delete the cell at the index specified by cell_number."
)


class NotebookEditTool(Tool):
    name = NOTEBOOK_EDIT_TOOL_NAME
    search_hint = "edit Jupyter notebook cells (.ipynb)"
    max_result_size_chars = 100_000
    should_defer = True
    input_schema = NotebookEditInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Replace the contents of a specific cell in a Jupyter notebook."

    async def prompt(self) -> str:
        return _NOTEBOOK_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return False

    def validate_input(self, input_: dict) -> ValidationResult:
        path = (input_ or {}).get("notebook_path", "")
        edit_mode = (input_ or {}).get("edit_mode") or "replace"
        cell_type = (input_ or {}).get("cell_type")
        cell_id = (input_ or {}).get("cell_id")

        if not path.lower().endswith(".ipynb"):
            return ValidationResult.fail(
                "File must be a Jupyter notebook (.ipynb file). For editing other file types, use the FileEdit tool.",
                error_code=2,
            )
        if edit_mode not in ("replace", "insert", "delete"):
            return ValidationResult.fail("Edit mode must be replace, insert, or delete.", error_code=4)
        if edit_mode == "insert" and not cell_type:
            return ValidationResult.fail("Cell type is required when using edit_mode=insert.", error_code=5)
        if not cell_id and edit_mode != "insert":
            return ValidationResult.fail("Cell ID must be specified when not inserting a new cell.", error_code=7)
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        path = args["notebook_path"]
        new_source = args["new_source"]
        cell_id = args.get("cell_id")
        cell_type = args.get("cell_type")
        edit_mode = args.get("edit_mode") or "replace"

        full = path if os.path.isabs(path) else os.path.join(read_cwd(context), path)

        if not os.path.exists(full):
            return ToolResult(data=f"Notebook file does not exist: {full}")
        try:
            with open(full, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:  # noqa: BLE001
            return ToolResult(data=f"Error reading notebook: {e}")

        try:
            notebook = json.loads(content)
        except json.JSONDecodeError:
            return ToolResult(data="Notebook is not valid JSON.")

        cells = notebook.get("cells", [])
        language = (notebook.get("metadata", {}) or {}).get("language_info", {}).get("name", "python")

        # 定位 cell
        cell_index = _find_cell_index(cells, cell_id)

        if edit_mode == "insert":
            if cell_index == -1:
                cell_index = 0  # 无 cell_id -> 插到开头
            else:
                cell_index += 1  # 插到指定 cell 之后
        elif cell_index == -1:
            return ToolResult(data=f'Cell with ID "{cell_id}" not found in notebook.')

        # replace 越界 -> 转为 insert
        if edit_mode == "replace" and cell_index == len(cells):
            edit_mode = "insert"
            if not cell_type:
                cell_type = "code"

        new_cell_id = _maybe_new_cell_id(notebook, edit_mode, cell_id)

        try:
            if edit_mode == "delete":
                cells.pop(cell_index)
            elif edit_mode == "insert":
                new_cell = _make_cell(cell_type or "code", new_source, new_cell_id)
                cells.insert(cell_index, new_cell)
            else:  # replace
                target = cells[cell_index]
                target["source"] = new_source
                if target.get("cell_type") == "code":
                    target["execution_count"] = None
                    target["outputs"] = []
                if cell_type and cell_type != target.get("cell_type"):
                    target["cell_type"] = cell_type
                    if cell_type == "code":
                        target.setdefault("execution_count", None)
                        target.setdefault("outputs", [])
                    else:
                        target.pop("execution_count", None)
                        target.pop("outputs", None)
        except IndexError:
            return ToolResult(data=f"Cell index {cell_index} out of range (notebook has {len(cells)} cells).")

        updated = json.dumps(notebook, indent=IPYNB_INDENT, ensure_ascii=False)
        try:
            with open(full, "w", encoding="utf-8") as f:
                f.write(updated)
        except Exception as e:  # noqa: BLE001
            return ToolResult(data=f"Error writing notebook: {e}")

        if edit_mode == "replace":
            msg = f"Updated cell {new_cell_id or cell_id} with {new_source}"
        elif edit_mode == "insert":
            msg = f"Inserted cell {new_cell_id} with {new_source}"
        else:
            msg = f"Deleted cell {cell_id}"
        return ToolResult(data=msg)


def _find_cell_index(cells: list, cell_id: str | None) -> int:
    """先按 cell.id 精确匹配,否则解析 cell-N 数值索引。对应原版 parseCellId。"""
    if not cell_id:
        return -1
    for i, c in enumerate(cells):
        if c.get("id") == cell_id:
            return i
    # cell-N 格式
    if cell_id.startswith("cell-"):
        try:
            return int(cell_id[len("cell-"):])
        except ValueError:
            pass
    # 纯数字
    try:
        return int(cell_id)
    except (ValueError, TypeError):
        pass
    return -1


def _maybe_new_cell_id(notebook: dict, edit_mode: str, cell_id: str | None) -> str | None:
    """nbformat>=4.5 才生成 id。对应原版 new_cell_id 逻辑。"""
    nbformat = notebook.get("nbformat", 4)
    nbformat_minor = notebook.get("nbformat_minor", 0)
    supports_id = nbformat > 4 or (nbformat == 4 and nbformat_minor >= 5)
    if not supports_id:
        return None
    if edit_mode == "insert":
        return "".join(random.choices(string.ascii_lowercase + string.digits, k=13))
    return cell_id


def _make_cell(cell_type: str, source: str, cell_id: str | None) -> dict:
    if cell_type == "markdown":
        cell = {"cell_type": "markdown", "source": source, "metadata": {}}
    else:
        cell = {"cell_type": "code", "source": source, "metadata": {},
                "execution_count": None, "outputs": []}
    if cell_id is not None:
        cell["id"] = cell_id
    return cell
