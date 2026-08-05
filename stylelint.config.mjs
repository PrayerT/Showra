export default {
  extends: ["stylelint-config-standard"],
  ignoreFiles: [
    "**/node_modules/**",
    "**/dist/**",
    "**/.next/**",
    "**/build/**",
    "**/coverage/**",
  ],
  rules: {
    "alpha-value-notation": "number",
    "color-function-notation": "legacy",
    "color-function-alias-notation": null,
    "color-hex-length": "short",
    "media-feature-range-notation": "prefix",
    "no-descending-specificity": null,
    "selector-not-notation": "simple",
  },
};
