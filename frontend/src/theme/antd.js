import { tokens } from "./tokens";

// antd is used only for analytics (docs/04 K43 (2)); same colours, radius and font as MUI.
export const antdTheme = {
  token: {
    colorPrimary: tokens.brand[600],
    colorSuccess: tokens.status.success,
    colorWarning: tokens.status.warning,
    colorError: tokens.status.danger,
    colorInfo: tokens.status.info,
    colorText: tokens.slate[900],
    colorTextSecondary: tokens.slate[500],
    colorBorderSecondary: tokens.slate[200],
    borderRadius: tokens.radius.control,
    borderRadiusLG: tokens.radius.card,
    fontFamily: tokens.font,
    fontSize: 14,
  },
  components: { Card: { paddingLG: 20 } },
};
