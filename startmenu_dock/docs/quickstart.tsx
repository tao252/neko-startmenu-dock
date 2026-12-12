import {
  Alert,
  Card,
  KeyValue,
  Page,
  Stack,
  StatusBadge,
  Step,
  Steps,
  Text,
  Tip,
} from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

/**
 * 快速上手引导（`[[plugin.ui.guide]]`，只读，不提供任何会改窗口的操作）。
 *
 * 状态来自 `@ui.context(id="dashboard")`，与主面板同一份数据。
 * 组件用法对齐内置插件 lifekit 的 `docs/quickstart.tsx`：
 * `Step` 需要 `index`，`KeyValue` 需要 `key`。
 */

type DockGuideState = {
  running?: boolean
  mode?: string
  client_found?: boolean
  start_menu_visible?: boolean
  settings?: {
    menu_width_px?: number
    menu_height_px?: number
    menu_top_px?: number
    tiles_right_px?: number
    enable_detach?: boolean
  }
}

export default function StartMenuDockQuickstartGuide(
  props: PluginSurfaceProps<DockGuideState>,
) {
  const state = props.state ?? {}
  const { t } = props
  const settings = state.settings ?? {}

  return (
    <Page title={t("panel.title")} subtitle={t("panel.subtitle")}>
      <Steps>
        <Step index="1" title={t("guide.step1.title")}>
          <Stack>
            <Text>{t("guide.step1.body")}</Text>
            <StatusBadge
              tone={state.running ? "success" : "warning"}
              label={state.running ? t("panel.status.on") : t("panel.status.stopped")}
            />
          </Stack>
        </Step>

        <Step index="2" title={t("guide.step2.title")}>
          <Stack>
            <Text>{t("guide.step2.body")}</Text>
            <StatusBadge
              tone={state.client_found ? "success" : "warning"}
              label={
                state.client_found
                  ? t("panel.status.clientFound")
                  : t("panel.status.clientMissing")
              }
            />
          </Stack>
        </Step>

        <Step index="3" title={t("guide.step3.title")}>
          <Text>{t("guide.step3.body")}</Text>
        </Step>

        <Step index="4" title={t("guide.step4.title")}>
          <Text>{t("guide.step4.body")}</Text>
        </Step>
      </Steps>

      <Card title={t("panel.calibrate.title")}>
        <Stack>
          <KeyValue
            items={[
              {
                key: "menu_width_px",
                label: t("panel.calibrate.menuWidth"),
                value: String(settings.menu_width_px ?? 1195),
              },
              {
                key: "menu_height_px",
                label: t("panel.calibrate.menuHeight"),
                value: String(settings.menu_height_px ?? 730),
              },
              {
                key: "menu_top_px",
                label: t("panel.calibrate.menuTop"),
                value: String(settings.menu_top_px ?? 310),
              },
              {
                key: "tiles_right_px",
                label: t("panel.calibrate.tilesRight"),
                value: String(settings.tiles_right_px ?? 640),
              },
            ]}
          />
          <Text>{t("panel.calibrate.hint")}</Text>
        </Stack>
      </Card>

      <Alert tone="info">{t("panel.tip")}</Alert>

      <Tip>{t("guide.notice")}</Tip>
    </Page>
  )
}
