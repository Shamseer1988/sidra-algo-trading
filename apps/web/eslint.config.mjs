import nextCoreWebVitals from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";

const eslintConfig = [
  ...nextCoreWebVitals,
  ...nextTypescript,
  // New in eslint-config-next 16 (React Compiler rules). The existing screens
  // predate them; report, do not fail, until they are reworked one by one.
  {
    rules: {
      "react-hooks/set-state-in-effect": "warn",
      "react-hooks/refs": "warn",
    },
  },
  {
    ignores: [".next/**", "node_modules/**", "dist/**", "next-env.d.ts"],
  },
];

export default eslintConfig;
