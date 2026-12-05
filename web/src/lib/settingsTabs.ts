/** The Settings dialog's tabs, also usable as ?settings=<tab> launch links. */
export const SETTINGS_TABS = [
  'mail',
  'addresses',
  'encryption',
  'my-ai',
  'import',
  'security',
  'people',
  'domains',
  'server',
  'ai',
  'translation',
  'policies',
] as const
export type SettingsTab = (typeof SETTINGS_TABS)[number]

/** Tabs about the whole server, for administrators: they open as Administration. */
const ADMIN_TABS: readonly SettingsTab[] = ['people', 'domains', 'server', 'ai', 'translation', 'policies']

export function isAdminTab(tab: SettingsTab): boolean {
  return ADMIN_TABS.includes(tab)
}
