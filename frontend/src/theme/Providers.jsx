import { ThemeProvider } from "@mui/material/styles";
import { muiTheme } from "./mui";

// No CssBaseline: the page around an island is styled by Tailwind (server-rendered shell).
export function Providers({ children }) {
  return <ThemeProvider theme={muiTheme}>{children}</ThemeProvider>;
}
