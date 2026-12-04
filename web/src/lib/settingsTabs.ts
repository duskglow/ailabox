/** The Settings dialog's tabs, also usable as ?settings=<tab> launch links. */
export const SETTINGS_TABS = ['mail', 'addresses', 'encryption', 'domains', 'import', 'ai', 'translation', 'server', 'security'] as const
export type SettingsTab = (typeof SETTINGS_TABS)[number]
