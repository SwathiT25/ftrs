// Minimal lint: the rules that turn into a white "Something went wrong" screen when broken (React error #310 = hooks called in a
// different order between renders, e.g. a useState after an early return). Run: npm run lint
import hooks from "eslint-plugin-react-hooks";
import tsParser from "@typescript-eslint/parser";
import tsPlugin from "@typescript-eslint/eslint-plugin";

export default [{
  files: ["frontend/**/*.ts", "frontend/**/*.tsx"],
  ignores: ["**/node_modules/**", "**/dist/**"],
  languageOptions: { parser: tsParser, parserOptions: { ecmaFeatures: { jsx: true } } },
  linterOptions: { reportUnusedDisableDirectives: "off" },
  plugins: { "react-hooks": hooks, "@typescript-eslint": tsPlugin },   // the plugin is only registered so existing "eslint-disable" comments resolve
  rules: { "react-hooks/rules-of-hooks": "error" },
}];
