import {
  Alert,
  Button,
  Card,
  Field,
  Grid,
  Input,
  Inline,
  Page,
  Select,
  Stack,
  StatCard,
  StatusBadge,
  Switch,
  Text,
  Tip,
  RefreshButton,
  useForm,
  useEffect,
  useToast,
} from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

/**
 * 设置面板。
 *
 * 数据来源与去向（与 __init__.py 的契约一一对应）：
 *   - 读：`props.state` —— 来自 `@ui.context(id="dashboard")` 的返回值；
 *   - 写：`props.api.call("dock_save_settings", {...})` / `dock_set_mode` / `dock_recalibrate` / `dock_calibrate`；
 *   - 刷新：`props.api.refresh()`。
 *
 * 组件签名按内置插件（lifekit / netease_music）的实际用法写：
 *   Input(value, onChange(value))、Select(value, options)、Switch(checked, onChange(bool))、
 *   Field(label, help, required)、StatCard(label, value)、StatusBadge(tone, label)。
 */

type RectShape = {
  left?: number
  top?: number
  right?: number
  bottom?: number
  width?: number
  height?: number
}

type DockSettings = {
  enabled?: boolean
  mode?: string
  gap_px?: number
  menu_width_px?: number
  menu_height_px?: number
  menu_top_px?: number
  tiles_right_px?: number
  enable_detach?: boolean
  align?: string
  height_mode?: string
  fixed_height?: number
  poll_ms?: number
  detach_threshold_px?: number
  hide_with_menu?: boolean
  restore_on_shutdown?: boolean
  debug_log?: boolean
}

type DockPanelState = {
  enabled?: boolean
  running?: boolean
  mode?: string
  phase?: string
  start_menu_found?: boolean
  start_menu_visible?: boolean
  client_found?: boolean
  client_count?: number
  last_action?: string
  last_error?: string | null
  error?: string | null
  ticks?: number
  client_rect?: RectShape | null
  target_rect?: RectShape | null
  detach_allowed?: boolean
  platform_ok?: boolean
  settings?: DockSettings
  message?: string | null
}

const MODES = ["docked", "detached", "hidden"]
const ALIGNS = ["top", "bottom", "stretch"]
const HEIGHT_MODES = ["match", "fixed"]

type SettingsForm = {
  gap_px: string
  align: string
  height_mode: string
  fixed_height: string
  detach_threshold_px: string
  hide_with_menu: boolean
  debug_log: boolean
}

const FALLBACK_FORM: SettingsForm = {
  gap_px: "0",
  align: "top",
  height_mode: "match",
  fixed_height: "720",
  detach_threshold_px: "24",
  hide_with_menu: true,
  debug_log: false,
}

type CalibrateForm = {
  menu_width_px: string
  menu_height_px: string
  menu_top_px: string
  tiles_right_px: string
}

const FALLBACK_CALIBRATE: CalibrateForm = {
  menu_width_px: "1195",
  menu_height_px: "730",
  menu_top_px: "310",
  tiles_right_px: "640",
}

function toForm(settings: DockSettings): SettingsForm {
  return {
    gap_px: String(settings.gap_px ?? 0),
    align: String(settings.align ?? "top"),
    height_mode: String(settings.height_mode ?? "match"),
    fixed_height: String(settings.fixed_height ?? 720),
    detach_threshold_px: String(settings.detach_threshold_px ?? 24),
    hide_with_menu: settings.hide_with_menu !== false,
    debug_log: !!settings.debug_log,
  }
}

function toCalibrateForm(settings: DockSettings): CalibrateForm {
  return {
    menu_width_px: String(settings.menu_width_px ?? 1195),
    menu_height_px: String(settings.menu_height_px ?? 730),
    menu_top_px: String(settings.menu_top_px ?? 310),
    tiles_right_px: String(settings.tiles_right_px ?? 640),
  }
}

function rectText(rect: RectShape | null | undefined): string {
  if (!rect || typeof rect.left !== "number") return "-"
  return `${rect.left}, ${rect.top} → ${rect.right}, ${rect.bottom} (${rect.width}×${rect.height})`
}

function unwrapAction(action: string, result: unknown): Record<string, any> {
  if (result && typeof result === "object") {
    const record = result as Record<string, any>
    if (record.result && typeof record.result === "object") return record.result
    return record
  }
  return {}
}

export default function StartMenuDockPanel(
  props: PluginSurfaceProps<DockPanelState>,
) {
  const state = props.state ?? {}
  const { t } = props
  const toast = useToast()

  const settings: DockSettings = state.settings ?? {}
  const settingsForm = useForm<SettingsForm>(toForm(settings))
  const calibrateForm = useForm<CalibrateForm>(toCalibrateForm(settings))

  useEffect(() => {
    settingsForm.setValues(toForm(settings))
    calibrateForm.setValues(toCalibrateForm(settings))
    // 只在关键字段变化时重置表单，避免用户正在输入时被刷新冲掉
  }, [
    settings.gap_px,
    settings.align,
    settings.height_mode,
    settings.fixed_height,
    settings.detach_threshold_px,
    settings.hide_with_menu,
    settings.debug_log,
    settings.menu_width_px,
    settings.menu_height_px,
    settings.menu_top_px,
    settings.tiles_right_px,
  ])

  const running = !!state.running
  const detachAllowed = state.detach_allowed === true || settings.enable_detach === true
  const currentMode = MODES.includes(String(state.mode)) ? String(state.mode) : "docked"
  const errorText = state.error || state.last_error || ""

  async function callWithFeedback(id: string, payload: Record<string, any>, successKey: string) {
    try {
      const result = unwrapAction(id, await props.api.call(id, payload))
      if (result.status === "error") {
        throw new Error(String(result.message || result.summary || t("errors.save_failed")))
      }
      await props.api.refresh()
      toast.success(
        result.message
          ? String(result.message)
          : typeof successKey === "string" && successKey
            ? t(successKey)
            : t("messages.ok"),
      )
      return result
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
      return null
    }
  }

  async function setMode(mode: string) {
    if (mode === "detached" && !detachAllowed) {
      toast.error(t("panel.mode.detachedHelp"))
      return
    }
    await callWithFeedback("dock_set_mode", { mode }, "messages.ok")
  }

  async function recalibrate() {
    await callWithFeedback("dock_recalibrate", {}, "messages.ok")
  }

  async function saveSettings() {
    const gap = Number(settingsForm.values.gap_px)
    const fixedHeight = Number(settingsForm.values.fixed_height)
    const threshold = Number(settingsForm.values.detach_threshold_px)
    if (!Number.isInteger(gap) || gap < 0 || gap > 400) {
      toast.error(t("errors.invalid_value") + " (gap_px)")
      return
    }
    if (!Number.isInteger(fixedHeight) || fixedHeight < 200 || fixedHeight > 2000) {
      toast.error(t("errors.invalid_value") + " (fixed_height)")
      return
    }
    if (!Number.isInteger(threshold) || threshold < 0 || threshold > 200) {
      toast.error(t("errors.invalid_value") + " (detach_threshold_px)")
      return
    }
    await callWithFeedback(
      "dock_save_settings",
      {
        gap_px: gap,
        align: settingsForm.values.align,
        height_mode: settingsForm.values.height_mode,
        fixed_height: fixedHeight,
        detach_threshold_px: threshold,
        hide_with_menu: !!settingsForm.values.hide_with_menu,
        debug_log: !!settingsForm.values.debug_log,
      },
      "messages.settings_saved",
    )
  }

  async function applyCalibration() {
    const width = Number(calibrateForm.values.menu_width_px)
    const height = Number(calibrateForm.values.menu_height_px)
    const top = Number(calibrateForm.values.menu_top_px)
    const tiles = Number(calibrateForm.values.tiles_right_px)
    if (!Number.isInteger(width) || width < 300 || width > 1920) {
      toast.error(t("errors.invalid_value") + " (menu_width_px)")
      return
    }
    if (!Number.isInteger(height) || height < 300 || height > 1080) {
      toast.error(t("errors.invalid_value") + " (menu_height_px)")
      return
    }
    if (!Number.isInteger(top) || top < 0 || top > 1080) {
      toast.error(t("errors.invalid_value") + " (menu_top_px)")
      return
    }
    if (!Number.isInteger(tiles) || tiles < 100 || tiles > 1920) {
      toast.error(t("errors.invalid_value") + " (tiles_right_px)")
      return
    }
    await callWithFeedback(
      "dock_calibrate",
      {
        menu_width_px: width,
        menu_height_px: height,
        menu_top_px: top,
        tiles_right_px: tiles,
      },
      "messages.settings_saved",
    )
  }

  return (
    <Page title={t("panel.title")} subtitle={t("panel.subtitle")}>
      <Stack>
        {state.platform_ok === false ? (
          <Alert tone="warning">{t("errors.unsupported_platform")}</Alert>
        ) : null}

        <Grid cols={4}>
          <StatCard
            label={t("panel.status.menu")}
            value={
              <StatusBadge
                tone={state.start_menu_visible ? "success" : "warning"}
                label={
                  state.start_menu_visible
                    ? t("panel.status.menuOpen")
                    : state.start_menu_found
                      ? t("panel.status.menuClosed")
                      : t("panel.status.unknown")
                }
              />
            }
          />
          <StatCard
            label={t("panel.status.client")}
            value={
              <StatusBadge
                tone={state.client_found ? "success" : "warning"}
                label={
                  state.client_found
                    ? t("panel.status.clientFound")
                    : t("panel.status.clientMissing")
                }
              />
            }
          />
          <StatCard
            label={t("panel.status.mode")}
            value={
              <StatusBadge
                tone="primary"
                label={t(`panel.mode.${currentMode}`)}
              />
            }
          />
          <StatCard
            label={t("panel.status.running")}
            value={running ? t("panel.status.on") : t("panel.status.stopped")}
          />
        </Grid>

        <Card title={t("panel.status.title")}>
          <Stack>
            <Inline align="center" justify="space-between">
              <Text>{t("panel.status.phase")}: {state.phase || "-"}</Text>
              <Text>{t("panel.status.lastAction")}: {state.last_action || "-"}</Text>
            </Inline>
            <Inline align="center" justify="space-between">
              <Text>{t("panel.status.detachAllowed")}: {detachAllowed ? t("panel.status.yes") : t("panel.status.no")}</Text>
              <Text>{t("panel.status.ticks")}: {String(state.ticks ?? 0)}</Text>
            </Inline>
            <Text>{t("panel.status.rect")}: {rectText(state.client_rect)}</Text>
            <Text>{t("panel.status.target")}: {rectText(state.target_rect)}</Text>
            {errorText ? <Alert tone="warning">{errorText}</Alert> : null}
            <RefreshButton label={t("panel.status.refresh")} />
          </Stack>
        </Card>

        <Card title={t("panel.mode.title")}>
          <Stack>
            <Inline justify="start" align="center">
              <Button
                tone={currentMode === "docked" ? "primary" : "default"}
                disabled={!running}
                onClick={() => setMode("docked")}
              >
                {t("panel.mode.docked")}
              </Button>
              <Button
                tone={currentMode === "detached" ? "primary" : "default"}
                disabled={!running || !detachAllowed}
                onClick={() => setMode("detached")}
              >
                {t("panel.mode.detached")}
              </Button>
              <Button
                tone={currentMode === "hidden" ? "primary" : "default"}
                disabled={!running}
                onClick={() => setMode("hidden")}
              >
                {t("panel.mode.hidden")}
              </Button>
              <Button disabled={!running} onClick={recalibrate}>
                {t("panel.mode.recalibrate")}
              </Button>
            </Inline>
            {!detachAllowed ? <Tip>{t("panel.mode.detachedHelp")}</Tip> : null}
          </Stack>
        </Card>

        <Card title={t("panel.settings.title")}>
          <Stack>
            <Field label={t("panel.settings.gap")} help={t("panel.settings.gapHelp")}>
              <Input
                value={settingsForm.values.gap_px}
                placeholder="0"
                onChange={(value) => settingsForm.setField("gap_px", String(value))}
              />
            </Field>

            <Field label={t("panel.settings.align")}>
              <Select
                value={settingsForm.values.align}
                options={ALIGNS.map((value) => ({
                  value,
                  label: t(`panel.align.${value}`),
                }))}
                onChange={(value) => settingsForm.setField("align", String(value))}
              />
            </Field>

            <Field label={t("panel.settings.heightMode")}>
              <Select
                value={settingsForm.values.height_mode}
                options={HEIGHT_MODES.map((value) => ({
                  value,
                  label: t(`panel.heightMode.${value}`),
                }))}
                onChange={(value) => settingsForm.setField("height_mode", String(value))}
              />
            </Field>

            <Field
              label={t("panel.settings.fixedHeight")}
              help={t("panel.settings.fixedHeightHelp")}
            >
              <Input
                value={settingsForm.values.fixed_height}
                placeholder="720"
                onChange={(value) => settingsForm.setField("fixed_height", String(value))}
              />
            </Field>

            <Field
              label={t("panel.settings.threshold")}
              help={t("panel.settings.thresholdHelp")}
            >
              <Input
                value={settingsForm.values.detach_threshold_px}
                placeholder="24"
                onChange={(value) =>
                  settingsForm.setField("detach_threshold_px", String(value))
                }
              />
            </Field>

            <Switch
              checked={!!settingsForm.values.hide_with_menu}
              label={t("panel.settings.hideWithMenu")}
              onChange={(value) => settingsForm.setField("hide_with_menu", !!value)}
            />
            <Text>{t("panel.settings.hideWithMenuHelp")}</Text>

            <Switch
              checked={!!settingsForm.values.debug_log}
              label={t("panel.settings.debugLog")}
              onChange={(value) => settingsForm.setField("debug_log", !!value)}
            />
            <Text>{t("panel.settings.debugLogHelp")}</Text>

            <Inline justify="end">
              <Button tone="success" onClick={saveSettings}>
                {t("panel.settings.save")}
              </Button>
            </Inline>
          </Stack>
        </Card>

        <Card title={t("panel.calibrate.title")}>
          <Stack>
            <Tip>{t("panel.calibrate.hint")}</Tip>
            <Field label={t("panel.calibrate.menuWidth")}>
              <Input
                value={calibrateForm.values.menu_width_px}
                placeholder="1195"
                onChange={(value) =>
                  calibrateForm.setField("menu_width_px", String(value))
                }
              />
            </Field>
            <Field label={t("panel.calibrate.menuHeight")}>
              <Input
                value={calibrateForm.values.menu_height_px}
                placeholder="730"
                onChange={(value) =>
                  calibrateForm.setField("menu_height_px", String(value))
                }
              />
            </Field>
            <Field label={t("panel.calibrate.menuTop")}>
              <Input
                value={calibrateForm.values.menu_top_px}
                placeholder="310"
                onChange={(value) =>
                  calibrateForm.setField("menu_top_px", String(value))
                }
              />
            </Field>
            <Field label={t("panel.calibrate.tilesRight")}>
              <Input
                value={calibrateForm.values.tiles_right_px}
                placeholder="640"
                onChange={(value) =>
                  calibrateForm.setField("tiles_right_px", String(value))
                }
              />
            </Field>
            <Inline justify="end">
              <Button tone="primary" onClick={applyCalibration}>
                {t("panel.calibrate.apply")}
              </Button>
            </Inline>
          </Stack>
        </Card>

        <Tip>{t("panel.tip")}</Tip>
      </Stack>
    </Page>
  )
}
