<template>
  <section class="page reopen-page" data-testid="reopen-board">
    <header class="page-head">
      <div>
        <h2>复开回访调度台</h2>
        <p class="page-desc">
          设备维修复开生成调度回执，船只调度按回执领取回访；旧航次与新回访确认后只留一份签到资格，回访做完才可归档。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="reopen-refresh" type="button" :disabled="busy" @click="reload">
          刷新调度台
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">待办理回访</span>
        <strong class="stat-value" data-testid="todo-count">{{ board?.待办理回访数 ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">进行中复开</span>
        <strong class="stat-value">{{ board?.进行中复开数 ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">当前选中</span>
        <strong class="stat-value stat-code">{{ activeRef || '—' }}</strong>
      </article>
    </div>

    <p v-if="errorMessage" class="error-text" role="alert">{{ errorMessage }}</p>
    <p v-if="actionMessage" class="action-msg" role="status" data-testid="action-message">{{ actionMessage }}</p>

    <!-- 机务复开入口：对 F9 原维修编号执行复开（重复点击幂等） -->
    <section class="panel" data-testid="reopen-entry">
      <h3>机务复开（同一维修编号）</h3>
      <div class="filter-bar">
        <label class="filter-item">
          <span>维修编号</span>
          <input v-model="maintNo" data-testid="reopen-maint-no" placeholder="WX-F9-20261205-01" />
        </label>
        <label class="filter-item grow">
          <span>复开原因（本次掉线）</span>
          <input v-model="reason" data-testid="reopen-reason" placeholder="下午验收又掉线" />
        </label>
        <button class="btn primary" data-testid="btn-reopen" type="button" :disabled="busy" @click="doReopen">
          {{ busy ? '处理中…' : '复开并生成调度回执' }}
        </button>
        <button class="btn" data-testid="btn-first-receipt" type="button" :disabled="busy" @click="doFirstReceipt">
          补交午前首次维修回执（B2）
        </button>
      </div>
      <p class="hint">同一掉线重复点击只返回同一张回执与同一条待办；补交的首次回执不会把复开记录结案。</p>
    </section>

    <!-- 复开回执 / 回访任务列表 -->
    <section class="panel">
      <h3>复开调度回执与回访待办</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>复开号 / 回执号</th><th>维修编号</th><th>设备</th><th>复开原因</th>
              <th>回访状态</th><th>指派船 / 方式</th><th>唯一签到航次</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="receipt in receipts"
              :key="String(receipt['复开号'])"
              :data-testid="`receipt-row-${String(receipt['复开号'])}`"
              :class="{ selected: String(receipt['复开号']) === activeRef }"
              @click="selectRef(String(receipt['复开号']))"
            >
              <td class="code-cell">{{ String(receipt['复开号']) }}</td>
              <td>{{ String(receipt['维修编号']) }}</td>
              <td>{{ String(receipt['设备编号'] || receipt['设备名称'] || '—') }}</td>
              <td>{{ String(receipt['复开原因'] || '—') }}</td>
              <td>
                <span class="tag" :data-status="visitOf(receipt)?.状态">{{ visitOf(receipt)?.状态 || String(receipt['状态']) }}</span>
              </td>
              <td>
                <template v-if="visitOf(receipt)?.指派船号">
                  {{ visitOf(receipt)?.指派船号 }}（{{ visitOf(receipt)?.领工方式 }}）
                </template>
                <span v-else class="muted">待调度</span>
              </td>
              <td class="code-cell">{{ visitOf(receipt)?.有效签到航次号 || '—' }}</td>
              <td>
                <button class="link" type="button" @click.stop="selectRef(String(receipt['复开号']))">查看调度</button>
              </td>
            </tr>
            <tr v-if="!receipts.length">
              <td colspan="8" class="empty-state">暂无复开回执，请先在上方执行复开。</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 选中回执的值班台操作区 -->
    <section v-if="activeReceipt" class="panel" data-testid="dispatch-panel">
      <h3>值班台调度：{{ activeRef }}</h3>

      <div v-if="candidates.length" class="candidate-grid">
        <article
          v-for="ship in candidates"
          :key="ship.船号"
          class="candidate-card"
          :data-testid="`candidate-${ship.船号}`"
          :class="{ disabled: !ship.可到场接手 }"
        >
          <div class="cand-head">
            <strong>{{ ship.船号 }} · {{ ship.船名 }}</strong>
            <span class="tag" :data-ok="ship.可到场接手 ? 'true' : 'false'">
              {{ ship.可到场接手 ? '可到场' : '已返航/不可接手' }}
            </span>
          </div>
          <p class="cand-line">资质：{{ ship.资质齐全 ? '齐全' : '不齐' }}｜{{ ship.资质说明 || '—' }}</p>
          <p class="cand-line">位置：{{ ship.当前位置 || '—' }}（{{ ship.在航状态 || '—' }}）</p>
          <p class="cand-line">关系：{{ ship.与本次回访关系 || '—' }}</p>
          <div class="cand-actions">
            <button
              class="btn primary"
              type="button"
              :disabled="busy || !!activeVisit?.指派船号 || !ship.可到场接手"
              :data-testid="`assign-${ship.船号}`"
              @click="doAssign(ship.船号, ship.建议领工方式 === '独立领工' ? '独立领工' : '追加领工')"
            >
              {{ ship.建议领工方式 === '独立领工' ? '独立领工' : '追加领工' }}
            </button>
            <button
              class="btn"
              type="button"
              :disabled="busy || !!activeVisit?.指派船号"
              :data-testid="`claim-${ship.船号}`"
              @click="doClaim(ship.船号)"
            >
              按回执认领
            </button>
          </div>
        </article>
      </div>

      <div class="action-grid">
        <button
          class="btn"
          type="button"
          :disabled="busy || activeVisit?.确认状态 === '已确认' || !activeVisit?.指派船号"
          data-testid="btn-confirm"
          @click="doConfirm"
        >
          调度确认（唯一签到资格）
        </button>
        <button class="btn" type="button" :disabled="busy" data-testid="btn-sign" @click="doSign">
          签到唯一回访航次
        </button>
        <label class="inline-field">
          <span>B2 真实返航时间</span>
          <input v-model="returnTime" placeholder="2026-12-05 15:40" />
        </label>
        <button class="btn" type="button" :disabled="busy" data-testid="btn-return" @click="doReturn">
          登记 B2 真实返航回执
        </button>
        <label class="inline-field grow">
          <span>回访结果</span>
          <input v-model="resultText" placeholder="复测 F9 在线，验收合格" />
        </label>
        <button
          class="btn primary"
          type="button"
          :disabled="busy || activeVisit?.状态 === '已归档'"
          data-testid="btn-result"
          @click="doResult"
        >
          提交回访结果
        </button>
        <button
          class="btn primary"
          type="button"
          :disabled="busy || activeVisit?.状态 !== '已完成待归档'"
          data-testid="btn-archive"
          @click="doArchive"
        >
          归档回访（做完才可归档）
        </button>
      </div>

      <div v-if="qual" class="qual-box" data-testid="qual-box">
        <p>
          调度确认后可签到资格：
          <strong :data-testid="`signable-count-${qual.可签到资格数}`">{{ qual.可签到资格数 }}</strong> 份
          →
          <code>{{ qual.可签到航次.join('、') || '—' }}</code>
        </p>
        <p v-if="activeVisit?.调度确认说明" class="hint">{{ activeVisit.调度确认说明 }}</p>
      </div>
    </section>

    <!-- 同一维修编号的追溯时间线 -->
    <section class="panel" data-testid="trace-panel">
      <h3>维修编号追溯：{{ maintNo }}</h3>
      <div v-if="trace" class="trace-grid">
        <div class="trace-col">
          <h4>首次换件</h4>
          <p v-if="firstParts.length">
            <span v-for="part in firstParts" :key="String(part['部件'])" class="part-chip">
              {{ String(part['部件']) }} × {{ String(part['数量']) }}
            </span>
          </p>
          <p v-else class="muted">暂无首次换件记录</p>
          <h4>复开原因链</h4>
          <ul class="reason-list">
            <li v-for="item in reopenRecords" :key="String(item['复开号'])">
              <code>{{ String(item['复开号']) }}</code>：{{ String(item['复开原因']) }}
              <span class="muted">（{{ String(item['复开时间']) }}，{{ String(item['状态']) }}）</span>
            </li>
            <li v-if="!reopenRecords.length" class="muted">暂无复开记录</li>
          </ul>
          <h4>首次维修回执</h4>
          <p v-for="rc in firstReceipts" :key="String(rc['回执号'])" class="receipt-line">
            <code>{{ String(rc['回执号']) }}</code> {{ String(rc['船号']) }} ·
            {{ rc['补交'] ? '补交' : '按时提交' }} · {{ String(rc['提交时间']) }}
          </p>
          <p v-if="!firstReceipts.length" class="muted">首次回执尚未补交</p>
        </div>
        <div class="trace-col">
          <h4>事件流水</h4>
          <ol class="timeline">
            <li v-for="ev in events" :key="Number(ev['id'])" :data-type="String(ev['类型'])">
              <span class="tl-time">{{ String(ev['时间']) }}</span>
              <span class="tl-title">{{ String(ev['标题']) }}</span>
              <span class="tl-detail">{{ String(ev['明细']) }}</span>
            </li>
            <li v-if="!events.length" class="muted">暂无事件</li>
          </ol>
        </div>
      </div>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { reopenApi, type Candidate, type Visit } from '@/api/reopen'

const DEFAULT_MAINT = 'WX-F9-20261205-01'

const board = ref<Awaited<ReturnType<typeof reopenApi.board>> | null>(null)
const trace = ref<Record<string, unknown> | null>(null)
const qual = ref<Awaited<ReturnType<typeof reopenApi.qualifications>> | null>(null)
const activeRef = ref('')
const maintNo = ref(DEFAULT_MAINT)
const reason = ref('下午验收又掉线')
const resultText = ref('复测 F9 浮标在线，换件模块工作正常，验收合格')
const returnTime = ref('')
const busy = ref(false)
const errorMessage = ref('')
const actionMessage = ref('')

type ReceiptRow = Record<string, unknown> & { 回访任务?: Visit | null; 候选船只?: Candidate[] }

const receipts = computed<ReceiptRow[]>(() =>
  ((board.value?.复开调度回执 as ReceiptRow[] | undefined) ?? []).slice().reverse(),
)

const activeReceipt = computed<ReceiptRow | null>(
  () => receipts.value.find((r) => String(r['复开号']) === activeRef.value) ?? null,
)

const activeVisit = computed<Visit | null>(() => activeReceipt.value?.回访任务 ?? null)

const candidates = computed<Candidate[]>(() => activeReceipt.value?.候选船只 ?? [])

const firstParts = computed<Array<Record<string, unknown>>>(() => {
  const first = trace.value?.['首次换件'] as Record<string, unknown> | undefined
  return (first?.['换件明细'] as Array<Record<string, unknown>> | undefined) ?? []
})
const reopenRecords = computed<Array<Record<string, unknown>>>(
  () => (trace.value?.['复开记录'] as Array<Record<string, unknown>>) ?? [],
)
const firstReceipts = computed<Array<Record<string, unknown>>>(
  () => (trace.value?.['首次维修回执'] as Array<Record<string, unknown>>) ?? [],
)
const events = computed<Array<Record<string, unknown>>>(
  () => (trace.value?.['事件流水'] as Array<Record<string, unknown>>) ?? [],
)

function visitOf(receipt: ReceiptRow): Visit | null {
  return (receipt['回访任务'] as Visit | null | undefined) ?? null
}

async function reload() {
  errorMessage.value = ''
  try {
    board.value = await reopenApi.board()
    const list = board.value.复开调度回执 as ReceiptRow[]
    if (!activeRef.value && list.length) {
      activeRef.value = String(list[list.length - 1]['复开号'])
    }
    if (activeRef.value) {
      const refMaint = activeReceipt.value?.['维修编号']
      if (refMaint) maintNo.value = String(refMaint)
      trace.value = await reopenApi.trace(maintNo.value)
      try {
        qual.value = await reopenApi.qualifications(activeRef.value)
      } catch {
        qual.value = null
      }
    } else {
      trace.value = await reopenApi.trace(maintNo.value)
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '调度台读取失败'
  }
}

async function run(action: () => Promise<{ ok?: boolean; message?: string }>) {
  busy.value = true
  errorMessage.value = ''
  actionMessage.value = ''
  try {
    const result = await action()
    if (result.ok === false) {
      errorMessage.value = result.message || '操作被业务规则拒绝'
    } else {
      actionMessage.value = result.message || '操作完成'
    }
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  } finally {
    busy.value = false
  }
}

function selectRef(ref: string) {
  activeRef.value = ref
  void reload()
}

function doReopen() {
  void run(() => reopenApi.reopen({ 维修编号: maintNo.value.trim(), 原因: reason.value.trim() }))
}

function doFirstReceipt() {
  void run(() => reopenApi.firstReceipt({ 维修编号: maintNo.value.trim(), 船号: 'B2' }))
}

function doAssign(shipNo: string, mode: string) {
  if (!activeRef.value) return
  void run(() => reopenApi.assign({ 复开号: activeRef.value, 船号: shipNo, 领工方式: mode }))
}

function doClaim(shipNo: string) {
  const receipt = activeReceipt.value
  if (!receipt || !receipt['回执号']) return
  void run(() => reopenApi.claim(String(receipt['回执号']), shipNo))
}

function doConfirm() {
  void run(() => reopenApi.confirm(activeRef.value))
}

function doSign() {
  void run(() => reopenApi.sign({ 复开号: activeRef.value }))
}

function doReturn() {
  void run(() => reopenApi.returnReceipt({ 船号: 'B2', 返航时间: returnTime.value || undefined }))
}

function doResult() {
  void run(() => reopenApi.result({ 复开号: activeRef.value, 回访结果: resultText.value }))
}

function doArchive() {
  void run(() => reopenApi.archive(activeRef.value))
}

onMounted(reload)
</script>

<style scoped>
.panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  margin: 14px 0;
}
.panel h3 {
  margin: 0 0 10px;
  font-size: 15px;
}
.hint {
  color: #64748b;
  font-size: 12px;
  margin: 6px 0 0;
}
.grow {
  flex: 1;
  min-width: 220px;
}
.code-cell code,
.code-cell {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
tr.selected {
  background: #eef6ff;
}
.tag {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  background: #eef2ff;
  color: #3730a3;
  font-size: 12px;
  white-space: nowrap;
}
.tag[data-status='已归档'] { background: #dcfce7; color: #166534; }
.tag[data-status='待调度'] { background: #fef3c7; color: #92400e; }
.tag[data-status='回访中'] { background: #dbeafe; color: #1e40af; }
.tag[data-status='已完成待归档'] { background: #fae8ff; color: #86198f; }
.tag[data-ok='false'] { background: #fee2e2; color: #991b1b; }
.candidate-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 12px;
  margin-bottom: 12px;
}
.candidate-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  background: #f8fafc;
}
.candidate-card.disabled {
  opacity: 0.65;
}
.cand-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}
.cand-line {
  margin: 3px 0;
  font-size: 12.5px;
  color: #334155;
}
.cand-actions {
  display: flex;
  gap: 8px;
  margin-top: 10px;
}
.action-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: flex-end;
}
.inline-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: #475569;
}
.inline-field input {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 6px 8px;
  min-width: 180px;
}
.qual-box {
  margin-top: 12px;
  padding: 10px 12px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  border-radius: 8px;
  font-size: 13px;
}
.action-msg {
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #166534;
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 13px;
}
.trace-grid {
  display: grid;
  grid-template-columns: minmax(260px, 0.8fr) 1.4fr;
  gap: 18px;
}
.trace-col h4 {
  margin: 12px 0 6px;
  font-size: 13px;
  color: #0f172a;
}
.part-chip {
  display: inline-block;
  background: #e0f2fe;
  color: #075985;
  border-radius: 6px;
  padding: 2px 8px;
  margin: 0 6px 6px 0;
  font-size: 12px;
}
.reason-list,
.timeline {
  margin: 0;
  padding-left: 18px;
  font-size: 12.5px;
  color: #334155;
}
.reason-list li { margin-bottom: 6px; }
.receipt-line { margin: 4px 0; font-size: 12.5px; }
.timeline { list-style: none; padding-left: 0; border-left: 2px solid #e2e8f0; }
.timeline li {
  position: relative;
  padding: 0 0 12px 14px;
}
.timeline li::before {
  content: '';
  position: absolute;
  left: -6px;
  top: 4px;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--brand, #2563eb);
}
.tl-time {
  display: block;
  font-family: ui-monospace, monospace;
  font-size: 11px;
  color: #94a3b8;
}
.tl-title { font-weight: 600; display: block; }
.tl-detail { color: #64748b; display: block; }
.muted { color: #94a3b8; }
@media (max-width: 900px) {
  .trace-grid { grid-template-columns: 1fr; }
}
</style>
