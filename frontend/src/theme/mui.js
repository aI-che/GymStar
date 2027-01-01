import { createTheme } from "@mui/material/styles";
import { tokens } from "./tokens";

export const muiTheme = createTheme({
  palette: {
    primary: { main: tokens.brand[600], dark: tokens.brand[700], light: tokens.brand[100] },
    success: { main: tokens.status.success },
    info: { main: tokens.status.info },
    warning: { main: tokens.status.warning },
    error: { main: tokens.status.danger },
    text: { primary: tokens.slate[900], secondary: tokens.slate[500] },
    divider: tokens.slate[200],
    background: { default: tokens.slate[50], paper: "#ffffff" },
  },
  shape: { borderRadius: tokens.radius.control },
  typography: {
    fontFamily: tokens.font,
    fontSize: 14,
    button: { textTransform: "none", fontWeight: 600 },
  },
  components: {
    MuiPaper: { styleOverrides: { rounded: { borderRadius: tokens.radius.card } } },
    MuiCard: { defaultProps: { variant: "outlined" } },
    MuiButtonBase: { defaultProps: { disableRipple: false } },
  },
});
