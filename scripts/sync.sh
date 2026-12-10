#!/usr/bin/env bash
set -euo pipefail

# ═══════════════════════════════════════════════════════════════════════════
# sync.sh — fork 上游同步脚本 (adrian9778/agave ⇄ anza-xyz/agave)
#
# SYNC_MODE 两种取值:
#   merge  (默认) git merge master → 原提交 SHA 不变、不重写历史、普通推送; 多一个 merge commit
#   rebase        git rebase master → 历史线性; 但 SHA 重写、需 --force-with-lease
# 两种都不丢工作分支的独有提交。绝不用 squash (会把独有提交压没)。
#
# 用法:
#   ./sync.sh --dry-run                       # 先看将做什么 (零副作用)
#   ./sync.sh                                 # 默认 merge
#   SYNC_MODE=rebase ./sync.sh                # 切 rebase
#   UPSTREAM_URL=git@github.adrian9778:x/y.git ./sync.sh   # 换上游
#
# 安全边界: 上游只读、从不 push; 所有写操作只落自己的 fork;
#           master 严格等于上游; 工作分支的处理只在 <DOCS_BRANCH> 上做。
#
# ⚠️ 前置条件 (2026-12-09 核对):
#   - 上游地址已验证: anza-xyz/agave 是 adrian9778/agave 的 parent (gh 确认),
#     且经 SSH host 别名 github.adrian9778 可读 (ls-remote 拿到 SHA)。
#   - 默认分支两侧均为 master。
#   - ⚠️ 当前 docs 工作提交 (edced10 "docs: add comprehensive ...") 位于 master 上。
#     运行本脚本会把 master 硬重置为上游, 该提交将从 master 历史移出 (reflog 可找回)。
#     同步前请先把 docs 工作移到 adrian 分支:  git branch adrian master && git push -u origin adrian
#     之后 master 才可安全重置为上游。
# ═══════════════════════════════════════════════════════════════════════════

# ── 可配置项(按项目改这里) ──────────────────────────────────────
UPSTREAM_REMOTE="${UPSTREAM_REMOTE:-upstream}"          # 上游 remote 名
UPSTREAM_URL="${UPSTREAM_URL:-git@github.adrian9778:anza-xyz/agave.git}"  # 上游 URL (已验证)
MAIN_REMOTE="${MAIN_REMOTE:-origin}"                    # 推送目标 remote(fork)
MAIN_BRANCH="${MAIN_BRANCH:-master}"                    # 主分支名 (两侧默认 master)
DOCS_BRANCH="${DOCS_BRANCH:-adrian}"                    # 工作分支名(只在这条分支上做对齐)
SYNC_MODE="${SYNC_MODE:-merge}"                         # merge(默认) | rebase
# ──────────────────────────────────────────────────────────────

DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

log()  { printf '\033[1;34m[sync]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[sync]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[sync]\033[0m %s\n' "$*" >&2; exit 1; }

run() {   # 统一执行入口: dry-run 只打印, 否则真跑
  if (( DRY_RUN )); then log "(dry-run) $*"; else log "$*"; "$@"; fi
}

# ── 自动定位 git 根目录 (别用 dirname $0 往上拼) ────────────────
cd_to_git_root() {
  local toplevel
  toplevel="$(git rev-parse --show-toplevel 2>/dev/null)" \
    || die "不在 git 仓库里"
  cd "$toplevel"
}

# ── stash: 只还原自己那条, 不动用户原有的 stash ─────────────────
STASHED=0
STASH_SHA=""

stash_workdir() {
  if [[ -z "$(git status --porcelain)" ]]; then STASHED=0; return; fi
  if (( DRY_RUN )); then log "(dry-run) git stash push --include-untracked ..."; STASHED=0; return; fi
  local out
  out="$(git stash push --include-untracked -m "sync.sh auto-stash $(date '+%F %T')")" || die "stash 失败"
  log "$out"
  STASHED=1
  STASH_SHA="$(git rev-parse 'stash@{0}' 2>/dev/null || true)"
}

restore_one_stash() {
  if (( ! STASHED )); then return; fi
  if [[ -z "$STASH_SHA" ]]; then
    warn "未记录到本次 stash 的 SHA, 跳过自动还原, 请手动 git stash list 检查"
    return
  fi
  local match
  match="$(git stash list --format='%H %gd' | awk -v s="$STASH_SHA" '$1==s{print $2; exit}')"
  if [[ -z "$match" ]]; then warn "本次 stash 已不在栈中, 跳过还原"; STASHED=0; return; fi
  if git stash apply --index "$match"; then
    git stash drop "$match" >/dev/null 2>&1 || true
    STASHED=0
  else
    warn "stash 还原有冲突, 本次改动仍完整保留在 $match, 请手动处理(不要 git stash clear)"
  fi
}
restore_stash() { restore_one_stash; }

# ── 失败恢复 + 备份清理 ─────────────────────────────────────────
BACKUP_BRANCH=""

cleanup_backup() {   # 仅成功路径调用
  if [[ -n "$BACKUP_BRANCH" ]] && git show-ref --verify -q "refs/heads/$BACKUP_BRANCH"; then
    run git branch -D "$BACKUP_BRANCH"
  fi
}

restore_on_failure() {
  local rc=$?
  trap - EXIT
  # 先清冲突中间态, 否则 stash 弹不回 (§3 坑 9)
  git rebase --abort >/dev/null 2>&1 || true
  git merge --abort >/dev/null 2>&1 || true
  if [[ -n "$BACKUP_BRANCH" ]] && git show-ref --verify -q "refs/heads/$BACKUP_BRANCH"; then
    if [[ "$(git branch --show-current)" == "$DOCS_BRANCH" ]]; then
      git reset --hard "$BACKUP_BRANCH" >/dev/null 2>&1 || true
    else
      git reset --hard >/dev/null 2>&1 || true
      git branch -f "$DOCS_BRANCH" "$BACKUP_BRANCH" >/dev/null 2>&1 || true
    fi
  else
    git reset --hard >/dev/null 2>&1 || true
  fi
  if (( STASHED )); then
    warn "中途失败(rc=$rc), 恢复现场与 stash 改动"
    restore_one_stash
  fi
  if [[ -n "$BACKUP_BRANCH" ]]; then
    warn "$DOCS_BRANCH 已恢复到同步前状态, $BACKUP_BRANCH 保留作回滚锚点, 确认后 git branch -D $BACKUP_BRANCH"
  fi
  # §1.11: 无论起步在哪个分支, 失败路径收尾都停在工作分支
  git checkout -f "$DOCS_BRANCH" >/dev/null 2>&1 || true
  exit "$rc"
}

# ── main 严格对齐上游 (reset --hard, 不 merge) ─────────────────
sync_main() {
  run git fetch --no-tags "$UPSTREAM_REMOTE" --prune   # --no-tags: 不拉上游 tag (§3 坑 17)
  run git fetch "$MAIN_REMOTE" --prune
  if (( DRY_RUN )); then
    log "(dry-run) 跳过 master 与上游比对/硬重置(需要真实 fetch 后的新 ref)"
    run git push --force-with-lease "$MAIN_REMOTE" "$MAIN_BRANCH"
    return
  fi
  local local_main upstream_main
  local_main="$(git rev-parse "$MAIN_BRANCH")"
  upstream_main="$(git rev-parse "$UPSTREAM_REMOTE/$MAIN_BRANCH")"
  if [[ "$local_main" == "$upstream_main" ]]; then
    log "已与上游一致"
  else
    local ahead
    ahead="$(git rev-list --count "${UPSTREAM_REMOTE}/${MAIN_BRANCH}..${MAIN_BRANCH}")"
    if [[ "$ahead" -gt 0 ]]; then
      warn "本地 $MAIN_BRANCH 有 $ahead 个 fork 独有提交, 将被 reset --hard 丢弃(reflog 可找回)"
    fi
    run git checkout "$MAIN_BRANCH"
    run git reset --hard "$UPSTREAM_REMOTE/$MAIN_BRANCH"   # 严格一致, 不 merge
  fi
  run git push --force-with-lease "$MAIN_REMOTE" "$MAIN_BRANCH"
}

# ── 工作分支对齐 main, 按 SYNC_MODE 走 merge/rebase ─────────────
sync_work() {
  if ! git show-ref --verify -q "refs/heads/$DOCS_BRANCH"; then
    if git ls-remote --exit-code --heads "$MAIN_REMOTE" "$DOCS_BRANCH" >/dev/null 2>&1; then
      run git checkout -b "$DOCS_BRANCH" "$MAIN_REMOTE/$DOCS_BRANCH"   # 本地没有但 fork 有: 先跟远端
    else
      run git checkout -b "$DOCS_BRANCH"                                # 两边都没有: 基于 main 新建
      run git push -u "$MAIN_REMOTE" "$DOCS_BRANCH"
    fi
    return
  fi
  run git checkout "$DOCS_BRANCH"                   # 只在这条分支上做
  run git fetch "$MAIN_REMOTE" --prune
  # 动手前校验本地工作分支与远端一致: 远端没有就 -u 推上去, 分叉了让用户先手动处理
  if git ls-remote --exit-code --heads "$MAIN_REMOTE" "$DOCS_BRANCH" >/dev/null 2>&1; then
    [[ "$(git rev-parse "$DOCS_BRANCH")" == "$(git rev-parse "$MAIN_REMOTE/$DOCS_BRANCH")" ]] \
      || die "本地 $DOCS_BRANCH 与 $MAIN_REMOTE/$DOCS_BRANCH 不一致, 先手动处理再同步"
  else
    run git push -u "$MAIN_REMOTE" "$DOCS_BRANCH"
  fi
  [[ "$(git rev-parse "$MAIN_REMOTE/$DOCS_BRANCH")" == "$(git rev-parse "$MAIN_BRANCH")" ]] && { log "已一致"; return; }

  local backup="${DOCS_BRANCH}-backup"
  run git branch -f "$backup" "$DOCS_BRANCH"        # 回滚锚点
  BACKUP_BRANCH="$backup"
  local base unique
  base="$(git merge-base "$DOCS_BRANCH" "$MAIN_BRANCH")"
  unique="$(git rev-list --count "$base..$DOCS_BRANCH")"
  [[ "$unique" -eq 0 ]] && { log "无独有提交, 快进到 main"; run git reset --hard "$MAIN_BRANCH"; cleanup_backup; return; }

  if [[ "$SYNC_MODE" == "rebase" ]]; then
    log "$DOCS_BRANCH 有 $unique 个独有提交, [rebase] 重放到 $MAIN_BRANCH 之后(逐个保留, 历史重写, 需强推)"
    run git rebase "$MAIN_BRANCH"
    run git push --force-with-lease "$MAIN_REMOTE" "$DOCS_BRANCH"
    run git reset --hard "$MAIN_REMOTE/$DOCS_BRANCH"
  else
    log "$DOCS_BRANCH 有 $unique 个独有提交, [merge] 把 $MAIN_BRANCH 合并进来(原提交 SHA 不变, 不重写历史, 普通推送)"
    if git merge-base --is-ancestor "$MAIN_BRANCH" "$DOCS_BRANCH"; then
      log "$MAIN_BRANCH 已包含在 $DOCS_BRANCH 中, 无需合并"
    else
      run git merge "$MAIN_BRANCH" --no-edit -m "merge: 同步 $MAIN_BRANCH 到 $DOCS_BRANCH"
    fi
    run git push "$MAIN_REMOTE" "$DOCS_BRANCH"        # 历史未改写 ⇒ 普通 push, 不强推
  fi
  cleanup_backup
}

# ── main ────────────────────────────────────────────────────────
main() {
  cd_to_git_root
  [[ -n "$(git branch --show-current)" ]] || die "detached HEAD, 先切到分支"
  case "$SYNC_MODE" in
    merge|rebase) ;;
    *) die "SYNC_MODE 只支持 merge|rebase (当前: $SYNC_MODE)" ;;
  esac

  # 上游 remote 不存在则先加 (需要 URL)
  if ! git remote get-url "$UPSTREAM_REMOTE" >/dev/null 2>&1; then
    if [[ -z "$UPSTREAM_URL" ]]; then
      die "UPSTREAM_REMOTE '$UPSTREAM_REMOTE' 不存在, 且未设置 UPSTREAM_URL — 请在脚本顶部填写上游地址"
    fi
    run git remote add "$UPSTREAM_REMOTE" "$UPSTREAM_URL"
  fi

  trap restore_on_failure EXIT
  stash_workdir
  sync_main
  sync_work
  trap - EXIT
  restore_stash
  log "✔ 同步完成, 当前停在 $DOCS_BRANCH"
}

main "$@"
