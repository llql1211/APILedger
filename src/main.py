"""
APILedger - API 账单管理工具 (命令行入口)

使用流程:
  1. 将 xlsx / csv / zip 账单文件放入 data/input/ 文件夹, 或直接指定路径
  2. 运行 pixi run start (等价于 pixi run python src/main.py)
     - 自动扫描导入 input/ 中的账单文件; 也可传入文件 / 目录路径
     - 同平台、文件名日期区段重叠的旧账单被新账单替换; 仅部分重叠时逐 key 合并
       (新旧都有且新值更低时默认保留旧值, 视为部分导出)
     - 不再被引用的旧归档账单自动移入 data/old/ 留档
     - 完成后生成 data/report.html 并自动用浏览器打开;
       开启 --workbuddy-report 时另生成 data/workbuddy_report.html (WorkBuddy 积分专题报告)
     - 指定路径导入时默认保留原文件; --delete-source 在成功后删除原位置文件

命令行参数:
    [路径 ...]     账单文件或目录 (可多个), 省略时扫描 data/input/
    --delete-source  指定路径导入成功后删除原位置文件 (默认保留)
    --legacy       走旧的冲突裁决流程 (逐条询问覆盖 / 跳过)
    --force        冲突全部覆盖, 不询问 (仅 --legacy 下生效)
    --yes          冲突全部跳过, 不询问 (仅 --legacy 下生效, 适合脚本)
    --dry-run      仅检测, 不写入不归档
    --replace-lower  部分重叠时也以新账单为准 (用于明确的向下修正)
    --no-report    只导入, 不生成报告
    --report-only  只根据现有数据库重新生成报告 (不导入账单、不重建数据库)
    --rebuild      原地全量重建数据库: 清空数据库, 直接读取 data/archive/ 重导
                   (成功文件原地保留; 失败文件退回 data/input/, 不读 input/)
                   完成后生成报告并打开浏览器
    --no-open      生成报告但不弹出浏览器
    --workbuddy-report  同时生成 WorkBuddy 积分专题报告 data/workbuddy_report.html
                   (默认关闭; 本机 pyproject.toml 的 start / report / rebuild 任务默认带上;
                   旧参数 --show-workbuddy-credits 保留为兼容别名)
"""

import argparse
import os
import sys
import webbrowser
from typing import Optional

from db import Database
from credit_db import CreditDatabase
from importer import (
    archive_raw_sources,
    collect_input_files,
    discard_prepared_input,
    discard_source_files,
    move_failed_archive_to_input,
    prepare_input_files,
    process_single_file,
    process_single_file_replace,
    scan_archive_files,
    commit_import,
    NoPresetError,
)
from report import (
    WORKBUDDY_REPORT_FILENAME,
    export_report,
    export_workbuddy_report,
)
from paths import CREDIT_DB_PATH


# ═══════════════════════════════════════════════════
# 冲突裁决
# ═══════════════════════════════════════════════════

def _print_conflict(index: int, total: int, conflict: dict):
    """打印单条冲突详情"""
    row = conflict.get("row", {})
    existing = conflict.get("existing", {})
    print(f"\n  冲突 {index}/{total}: "
          f"{row.get('bill_start', '')} | {row.get('platform', '')} | "
          f"{row.get('project', '')} | {row.get('model', '')} | {row.get('type', '')}")
    print(f"    已有: tokens={int(existing.get('tokens', 0) or 0):,}  "
          f"cost=¥{float(existing.get('cost', 0.0) or 0.0):.4f}  "
          f"(来源: {conflict.get('old_file', '')})")
    print(f"    本次: tokens={int(row.get('tokens', 0) or 0):,}  "
          f"cost=¥{float(row.get('cost', 0.0) or 0.0):.4f}  "
          f"(来源: {conflict.get('new_file', '')})")


def ask_conflicts(conflicts: list, filename: str) -> tuple:
    """
    逐条询问冲突裁决。

    返回 (overwrite_rows, aborted):
      overwrite_rows  用户决定覆盖的行列表
      aborted         用户选择中止整个导入
    """
    total = len(conflicts)
    print(f"\n  [冲突] {filename}: 发现 {total} 条冲突数据")
    print("  可选: [y]覆盖本条  [n]跳过本条  [a]覆盖全部  [s]跳过全部  [q]中止导入")

    overwrite: list = []
    i = 0
    while i < total:
        c = conflicts[i]
        _print_conflict(i + 1, total, c)
        try:
            ans = input("  裁决 (y/n/a/s/q): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = "q"

        if ans == "y":
            overwrite.append(c["row"])
            i += 1
        elif ans == "n":
            i += 1
        elif ans == "a":
            overwrite.extend(c["row"] for c in conflicts[i:])
            print(f"  → 覆盖剩余 {total - i} 条冲突")
            i = total
        elif ans == "s":
            print(f"  → 跳过剩余 {total - i} 条冲突")
            i = total
        elif ans == "q":
            print("  → 已中止导入 (本文件未写入, 未归档)")
            return overwrite, True
        else:
            print("  无效输入, 请输入 y / n / a / s / q")
            continue
    return overwrite, False


# ═══════════════════════════════════════════════════
# 导入流程 (默认: 新账单替换重叠旧账单)
# ═══════════════════════════════════════════════════

def run_import_replace(
    db: Database,
    files: list,
    dry_run: bool = False,
    replace_lower: bool = False,
    delete_source: bool = False,
    credit_db: Optional[CreditDatabase] = None,
) -> dict:
    """
    按"新账单替换旧账单"方式导入给定文件列表。

    每个文件: 同平台、文件名日期区段重叠的旧账单被替换; 区段不重叠的累加。
    仅部分重叠的旧账单逐 key 合并, 新值更低时默认保留旧值 (replace_lower 强制以新值为准)。
    input/ 之外的来源文件默认复制归档、保留原文件; delete_source=True 时
    导入成功后删除原位置文件。
    返回统计 dict。
    """
    # 原始文件归档推迟到导入成功之后: 失败时 input/ 中的原文件保持原位不动
    prepared = prepare_input_files(files, archive_raw=False, keep_source=True)

    if not prepared:
        print("没有待导入文件。")
        return {"files": 0, "records": 0, "written": 0, "replaced": 0,
                "merged": 0, "kept": 0, "credits": 0, "errors": 0}

    print(f"发现 {len(prepared)} 个待导入文件 (同平台日期重叠的旧账单将被替换/合并)\n")

    stats = {"files": len(prepared), "records": 0, "written": 0, "replaced": 0,
             "merged": 0, "kept": 0, "credits": 0, "errors": 0}

    for item in prepared:
        fname = os.path.basename(item.path)
        try:
            res = process_single_file_replace(
                db, item.path, dry_run=dry_run,
                replace_lower=replace_lower, keep_source=True,
                credit_db=credit_db,
            )
        except NoPresetError as e:
            print(f"\n  [跳过] {fname}: 无匹配预设")
            for line in str(e).splitlines():
                print(f"      {line.strip()}")
            print()
            discard_prepared_input(item)
            stats["errors"] += 1
            continue
        except Exception as e:
            print(f"  [错误] {fname}: {e}\n")
            discard_prepared_input(item)
            stats["errors"] += 1
            continue

        stats["records"] += res["records"]
        stats["written"] += res["written"]
        stats["replaced"] += len(res["replaced"])
        stats["merged"] += len(res["merged"])
        stats["kept"] += res["kept"]
        stats["credits"] += res.get("credits", 0)

        if not dry_run:
            archive_raw_sources(item, keep_source=True)
            print(f"  已写入 {res['written']} 条, 文件已归档\n")
            if delete_source:
                discard_source_files(item.sources)

    _print_import_summary(stats, dry_run)
    return stats


def _print_import_summary(stats: dict, dry_run: bool) -> None:
    """替换模式导入汇总"""
    print("=" * 50)
    parts = [f"处理 {stats['files']} 个文件"]
    # dry-run 没写库, 报解析量; 正常导入报真正写入的行数 (保留旧值的行不写)
    parts.append(f"解析 {stats['records']} 条" if dry_run else f"写入 {stats['written']} 条")
    if stats["replaced"] > 0:
        parts.append(f"替换旧账单 {stats['replaced']} 个")
    if stats["merged"] > 0:
        parts.append(f"合并部分重叠旧账单 {stats['merged']} 个")
    if stats["kept"] > 0:
        parts.append(f"保留旧值 {stats['kept']} 条")
    if stats.get("credits", 0) > 0:
        parts.append(f"积分 {stats['credits']} 条")
    if stats["errors"] > 0:
        parts.append(f"{stats['errors']} 个文件出错")
    suffix = " (dry-run, 未写入未归档)" if dry_run else ""
    print(f"导入完成: {' | '.join(parts)}{suffix}")


# ═══════════════════════════════════════════════════
# 全量重建 (原地读 archive/, 不搬文件)
# ═══════════════════════════════════════════════════

def run_rebuild(db: Database, replace_lower: bool = False,
                credit_db: CreditDatabase = None) -> dict:
    """
    原地全量重建数据库: 清空现有记录, 直接读取 data/archive/ 中的账单重导。

    成功文件原地保留在 archive/; 单个文件失败时把该文件退回 input/ 待处理,
    并计入 errors, 继续处理其余文件。也不读取 data/input/ 中原本就有的文件。
    文件逐个走默认替换流程 (同一套删旧 + 写新事务)。返回统计 dict。

    积分库 (data/workbuddy_credit.db) 与主库同步清空、从 archive/ 重导。
    """
    files = scan_archive_files()
    if not files:
        raise FileNotFoundError(
            "data/archive/ 中没有可导入的账单文件, 已中止重建 (数据库未改动)"
        )

    db.clear()
    if credit_db is not None:
        credit_db.clear()
    print(f"[重建] 清空数据库, 从 data/archive/ 重新导入 {len(files)} 个文件\n")

    stats = {"files": len(files), "records": 0, "written": 0, "replaced": 0,
             "merged": 0, "kept": 0, "credits": 0, "errors": 0}
    for fpath in files:
        fname = os.path.basename(fpath)
        try:
            res = process_single_file_replace(
                db, fpath, replace_lower=replace_lower, keep_source=True,
                manage_files=False, credit_db=credit_db,
            )
        except NoPresetError as e:
            print(f"\n  [跳过] {fname}: 无匹配预设")
            for line in str(e).splitlines():
                print(f"      {line.strip()}")
            print()
            move_failed_archive_to_input(fpath)
            stats["errors"] += 1
            continue
        except Exception as e:
            print(f"  [错误] {fname}: {e}\n")
            move_failed_archive_to_input(fpath)
            stats["errors"] += 1
            continue

        stats["records"] += res["records"]
        stats["written"] += res["written"]
        stats["replaced"] += len(res["replaced"])
        stats["merged"] += len(res["merged"])
        stats["kept"] += res["kept"]
        stats["credits"] += res.get("credits", 0)

    _print_import_summary(stats, False)
    return stats


# ═══════════════════════════════════════════════════
# 导入流程 (旧: 冲突裁决, --legacy)
# ═══════════════════════════════════════════════════

def run_import_legacy(
    db: Database,
    files: list,
    mode: str = "ask",
    dry_run: bool = False,
    delete_source: bool = False,
    credit_db: CreditDatabase = None,
) -> dict:
    """
    按旧冲突裁决流程导入给定文件列表。

    mode: 'ask' (逐条询问) / 'force' (全部覆盖) / 'skip' (全部跳过)
    指定路径默认复制归档、保留原文件; delete_source=True 时导入成功后删除。
    返回统计 dict。
    """
    prepared = prepare_input_files(files, archive_raw=False, keep_source=True)

    if not prepared:
        print("没有待导入文件。")
        return {"new": 0, "merge": 0, "same": 0, "conflicts": 0, "errors": 0, "files": 0}

    print(f"发现 {len(prepared)} 个待导入文件\n")

    stats = {"new": 0, "merge": 0, "same": 0, "conflicts": 0, "errors": 0,
             "files": len(prepared)}

    for item in prepared:
        fpath = item.path
        fname = os.path.basename(fpath)
        try:
            res = process_single_file(
                db, fpath, keep_source=True, credit_db=credit_db
            )
        except NoPresetError as e:
            print(f"\n  [跳过] {fname}: 无匹配预设")
            for line in str(e).splitlines():
                print(f"      {line.strip()}")
            print()
            discard_prepared_input(item)
            stats["errors"] += 1
            continue
        except Exception as e:
            print(f"  [错误] {fname}: {e}\n")
            discard_prepared_input(item)
            stats["errors"] += 1
            continue

        n_new = res.get("new_count", 0)
        n_merge = res.get("merge_count", 0)
        n_same = res.get("same_count", 0)
        conflicts = res.get("conflicts", [])
        n_conflicts = len(conflicts)

        merge_msg = f", 互补合并 {n_merge} 条" if n_merge else ""
        print(f"  检测结果: 新增 {n_new} 条{merge_msg}, 无变化 {n_same} 条, 冲突 {n_conflicts} 条")

        if dry_run:
            print("  (dry-run 模式, 跳过写入和归档)\n")
            stats["new"] += n_new
            stats["merge"] += n_merge
            stats["same"] += n_same
            stats["conflicts"] += n_conflicts
            continue

        # ── 冲突处理 ──
        if n_conflicts > 0:
            if mode == "force":
                print(f"  --force 模式: 覆盖 {n_conflicts} 条冲突")
                written = commit_import(
                    db, fpath, res, force_overwrite_conflicts=True,
                    keep_source=True, credit_db=credit_db,
                )
            elif mode == "skip":
                print(f"  跳过 {n_conflicts} 条冲突 (仅写入新增)")
                written = commit_import(
                    db, fpath, res, force_overwrite_conflicts=False,
                    keep_source=True, credit_db=credit_db,
                )
            else:
                overwrite, aborted = ask_conflicts(conflicts, fname)
                if aborted:
                    # 中止: 只写入新增和互补部分, 冲突行不写入, 文件不归档
                    to_write = list(res.get("_new_records", [])) + res.get("_merge_records", [])
                    if to_write:
                        db.upsert_batch(to_write)
                    discard_prepared_input(item)
                    stats["new"] += n_new
                    stats["merge"] += n_merge
                    stats["same"] += n_same
                    stats["conflicts"] += n_conflicts
                    return stats
                written = commit_import(
                    db, fpath, res,
                    force_overwrite_conflicts=False,
                    overwrite_rows=overwrite,
                    keep_source=True, credit_db=credit_db,
                )
        else:
            written = commit_import(
                db, fpath, res, force_overwrite_conflicts=True,
                keep_source=True, credit_db=credit_db,
            )

        archive_raw_sources(item, keep_source=True)
        print(f"  已写入 {written} 条, 文件已归档\n")
        if delete_source:
            discard_source_files(item.sources)
        stats["new"] += n_new
        stats["merge"] += n_merge
        stats["same"] += n_same
        stats["conflicts"] += n_conflicts

    # 汇总
    print("=" * 50)
    parts = []
    if stats["new"] > 0:
        parts.append(f"新增/更新 {stats['new']} 条")
    if stats["merge"] > 0:
        parts.append(f"互补合并 {stats['merge']} 条")
    if stats["same"] > 0:
        parts.append(f"{stats['same']} 条无变化已跳过")
    if stats["conflicts"] > 0:
        parts.append(f"{stats['conflicts']} 条冲突")
    if stats["errors"] > 0:
        parts.append(f"{stats['errors']} 个文件出错")
    print(f"导入完成: {' | '.join(parts)}" if parts else "导入完成")
    return stats


# ═══════════════════════════════════════════════════
# 入口
# ═══════════════════════════════════════════════════

def open_in_browser(path: str):
    """用系统默认浏览器打开报告文件"""
    url = "file:///" + path.replace(os.sep, "/")
    webbrowser.open(url)


def generate_reports(
    db: Database,
    credit_db: CreditDatabase,
    with_workbuddy: bool = False,
    no_open: bool = False,
) -> tuple:
    """
    生成报告文件并返回 (通用报告路径, WorkBuddy 专题报告路径或 "")。

    通用报告始终生成且不读取积分库; with_workbuddy=True 时额外生成专题报告。
    关闭专题报告时不删除旧文件, 仅提示可能过期。
    """
    path = export_report(db)
    print(f"\n报告已生成: {path}")
    wb_path = ""
    if with_workbuddy:
        wb_path = export_workbuddy_report(db, credit_db=credit_db)
        print(f"WorkBuddy 专题报告已生成: {wb_path}")
    else:
        stale = os.path.join(os.path.dirname(path), WORKBUDDY_REPORT_FILENAME)
        if os.path.exists(stale):
            print(f"提示: 未生成 WorkBuddy 专题报告; 旧专题报告仍在 {stale}, 可能已过期")
    if not no_open:
        open_in_browser(path)
        if wb_path:
            open_in_browser(wb_path)
    return path, wb_path


def main():
    # Windows 控制台默认多为 GBK, 输出 ¥ 等字符会 UnicodeEncodeError 直接中断收尾提示;
    # 改为不可编码字符用 ? 顶替 (报告已生成, 不该因一行提示崩掉)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(description="APILedger - API 账单管理")
    parser.add_argument(
        "paths", nargs="*", metavar="路径",
        help="账单文件或目录 (可多个); 省略时扫描 data/input/",
    )
    parser.add_argument(
        "--delete-source", action="store_true",
        help="指定路径导入成功后删除原位置文件 (默认保留; data/input/ 内的文件始终移走)",
    )
    parser.add_argument("--legacy", action="store_true",
                        help="走旧的冲突裁决流程 (逐条询问覆盖 / 跳过)")
    parser.add_argument("--force", action="store_true", help="有冲突时强制覆盖, 不询问 (仅 --legacy)")
    parser.add_argument("--yes", action="store_true", help="有冲突时全部跳过, 不询问 (仅 --legacy)")
    parser.add_argument("--dry-run", action="store_true", help="仅检测, 不写入不归档")
    parser.add_argument("--replace-lower", action="store_true",
                        help="部分重叠时也以新账单为准 (用于明确的向下修正)")
    parser.add_argument("--no-report", action="store_true", help="只导入, 不生成报告")
    parser.add_argument("--report-only", action="store_true",
                        help="只根据现有数据库重新生成报告 (不导入账单、不重建数据库)")
    parser.add_argument("--rebuild", action="store_true",
                         help="原地全量重建数据库: 清空数据库后直接读取 data/archive/ "
                              "重新导入 (成功文件原地保留, 失败文件退回 data/input/)")
    parser.add_argument("--no-open", action="store_true", help="生成报告但不弹出浏览器")
    parser.add_argument(
        "--workbuddy-report", "--show-workbuddy-credits",
        dest="workbuddy_report", action="store_true",
        help="同时生成 WorkBuddy 积分专题报告 data/workbuddy_report.html "
             "(默认关闭; pyproject.toml 的 start / report / rebuild 任务默认带上; "
             "旧参数 --show-workbuddy-credits 保留为兼容别名)",
    )
    args = parser.parse_args()

    if args.force and args.yes:
        parser.error("--force 与 --yes 不能同时使用")
    if args.report_only and args.no_report:
        parser.error("--report-only 与 --no-report 不能同时使用")
    if args.report_only and args.paths:
        parser.error("--report-only 不接受账单路径")
    if args.rebuild:
        if args.report_only:
            parser.error("--rebuild 与 --report-only 不能同时使用")
        if args.paths:
            parser.error("--rebuild 不接受账单路径 (只读 data/archive/)")
        if args.dry_run:
            parser.error("--rebuild 不支持 --dry-run")
        if args.legacy:
            parser.error("--rebuild 使用默认替换流程, 不支持 --legacy")
        if args.force or args.yes:
            parser.error("--rebuild 使用默认替换流程, 不支持 --force / --yes")
        if args.delete_source:
            parser.error("--rebuild 不移动/不删除文件, 不支持 --delete-source")

    files = []
    if not args.report_only and not args.rebuild:
        try:
            files = collect_input_files(args.paths)
        except (FileNotFoundError, ValueError) as e:
            parser.error(str(e))

    if args.delete_source and not args.paths:
        print("提示: 未指定路径, data/input/ 中的文件归档后本就会移走,"
              " --delete-source 无额外作用")

    db = Database()
    db.connect()
    credit_db = CreditDatabase()
    credit_db.connect()
    try:
        if args.rebuild:
            try:
                run_rebuild(db, replace_lower=args.replace_lower,
                            credit_db=credit_db)
            except FileNotFoundError as e:
                parser.error(str(e))
            if not args.no_report:
                generate_reports(db, credit_db, args.workbuddy_report, args.no_open)
            return

        if args.report_only:
            generate_reports(db, credit_db, args.workbuddy_report, args.no_open)
            return

        if args.legacy:
            if args.force:
                mode = "force"
            elif args.yes:
                mode = "skip"
            else:
                mode = "ask"
            if args.replace_lower:
                print("提示: --replace-lower 仅在默认替换流程生效, 本次已忽略")
            run_import_legacy(db, files, mode=mode, dry_run=args.dry_run,
                              delete_source=args.delete_source,
                              credit_db=credit_db)
        else:
            if args.force or args.yes:
                print("提示: --force / --yes 仅在 --legacy 下生效, 本次已忽略"
                      " (默认流程为替换/合并重叠旧账单)")
            run_import_replace(db, files, dry_run=args.dry_run,
                               replace_lower=args.replace_lower,
                               delete_source=args.delete_source,
                               credit_db=credit_db)

        if not args.dry_run and not args.no_report:
            generate_reports(db, credit_db, args.workbuddy_report, args.no_open)
    finally:
        credit_db.close()
        db.close()


if __name__ == "__main__":
    main()
