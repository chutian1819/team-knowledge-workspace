import type { WritingPackageEntry, WritingRule } from '@/api/research'

export type PackageReviewEntry = WritingPackageEntry & { template_id: string }
export function packageReviewEntry(rule: WritingRule): PackageReviewEntry {
  return { source_rule_id: rule.id, source_version: rule.version, name: rule.name, instruction: rule.instruction, template_id: rule.template_id, reviewed: false }
}
export function packageEntryValid(entry: PackageReviewEntry): boolean {
  return !!entry.name.trim() && [...entry.name.trim()].length <= 80 && !!entry.instruction.trim() && new TextEncoder().encode(entry.instruction.trim()).length <= 1200
}
export function packageRecipientPreview(entries: PackageReviewEntry[]) {
  return entries.map(entry => ({ name: entry.name.trim(), instruction: entry.instruction.trim(), template_id: entry.template_id }))
}
export function packagePublishEntries(entries: PackageReviewEntry[]): WritingPackageEntry[] {
  return entries.map(entry => ({ source_rule_id: entry.source_rule_id, source_version: entry.source_version, name: entry.name.trim(), instruction: entry.instruction.trim(), reviewed: entry.reviewed }))
}
export function packageReviewWarnings(text: string): string[] {
  const result: string[] = []
  if (/[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}/.test(text)) result.push('邮箱地址')
  if (/https?:\/\/|www\./i.test(text)) result.push('网址或内部链接')
  if (/(?:\+?\d[\d ()-]{6,}\d)/.test(text)) result.push('电话、编号或长数字')
  if (/\d{2,}|百分之|万元|亿元/.test(text)) result.push('具体数字、日期或金额')
  return result
}
