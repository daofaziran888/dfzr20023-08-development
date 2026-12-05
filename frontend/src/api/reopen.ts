/** 复开回访调度接口封装：复开回执、调度待办、领工确认、签到返航、结果归档与追溯。 */
import { request } from './client'

export type DispatchResult = {
  ok: boolean
  message?: string
  [key: string]: unknown
}

async function postJson<T = DispatchResult>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  if (!response.ok) throw new Error(`接口返回 ${response.status}，操作未完成`)
  return (await response.json()) as T
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}，数据读取失败`)
  return (await response.json()) as T
}

export type Candidate = {
  船号: string
  船名?: string
  船长?: string
  资质齐全?: boolean
  回访资格?: boolean
  资质说明?: string
  当前位置?: string
  在航状态?: string
  计划返航时间?: string
  实际返航时间?: string | null
  是否已真实返航?: boolean
  可到场接手?: boolean
  与本次回访关系?: string
  建议领工方式?: string
}

export type Visit = {
  id?: number
  回访号: string
  复开号: string
  回执号: string
  维修编号: string
  设备编号?: string
  复开原因?: string
  状态: string
  确认状态?: string
  领工方式?: string | null
  指派船号?: string | null
  指派船名?: string | null
  航次号?: string | null
  有效签到航次号?: string | null
  调度确认说明?: string | null
  回访结果?: string | null
  认领入口?: { 路径?: string; 动作?: string }
}

export type Board = {
  ok: boolean
  待办理回访数: number
  进行中复开数: number
  状态统计: Record<string, number>
  调度待办: Visit[]
  复开调度回执: Array<Record<string, unknown>>
  重点船只: Array<Record<string, unknown>>
}

export const reopenApi = {
  board: () => getJson<Board>('/api/reopen/board'),
  trace: (maintNo: string) => getJson<Record<string, unknown>>(`/api/reopen/trace/${encodeURIComponent(maintNo)}`),
  takeover: (ref: string) =>
    getJson<{ ok: boolean; 能接手的人: Candidate[]; 待调度事项?: Visit }>(
      `/api/reopen/takeover?ref=${encodeURIComponent(ref)}`,
    ),
  qualifications: (ref: string) =>
    getJson<{ ok: boolean; 可签到资格数: number; 可签到航次: string[]; 唯一可签到航次?: string }>(
      `/api/reopen/qualifications?ref=${encodeURIComponent(ref)}`,
    ),
  reopen: (values: { 维修编号?: string; 设备编号?: string; 原因: string }) =>
    postJson('/api/reopen/reopen', values),
  firstReceipt: (values: Record<string, unknown>) =>
    postJson('/api/reopen/first-receipt', values),
  assign: (values: { 复开号: string; 船号: string; 领工方式: string }) =>
    postJson('/api/reopen/assign', values),
  claim: (receiptNo: string, shipNo: string) =>
    postJson(`/api/reopen/claim/${encodeURIComponent(receiptNo)}`, { 船号: shipNo }),
  confirm: (复开号: string) => postJson('/api/reopen/confirm', { 复开号 }),
  returnReceipt: (values: { 船号: string; 返航时间?: string }) =>
    postJson('/api/reopen/return-receipt', values),
  sign: (values: { 复开号?: string; 航次号?: string; 船号?: string }) =>
    postJson('/api/reopen/sign', values),
  result: (values: { 复开号: string; 回访结果: string; 验收结论?: string }) =>
    postJson('/api/reopen/result', values),
  archive: (复开号: string) => postJson('/api/reopen/archive', { 复开号 }),
}
