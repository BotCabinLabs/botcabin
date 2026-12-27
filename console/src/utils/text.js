// 展示层脱敏：本机用户名路径统一折叠为 ~，避免截图/投屏泄露账号名。
// 非系统盘（D: 之后）的绝对路径也折叠目录，只保留文件名。
export function maskPaths(value) {
  return String(value ?? '')
    .replace(/[A-Z]:\\(?:\\)?Users\\(?:\\)?[^\\\s'"]+/gi, '~')
    .replace(/\b[D-Z]:\\(?:\\)?(?:[^\\\r\n'"]+\\(?:\\)?)+/gi, '~\\')
}
