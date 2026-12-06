// 화면 주소: # 뒤 경로. 예) href("flow", "order", "O1202-03") → "#/flow/order/O1202-03"
export const href = (...path: string[]) => "#/" + path.map(encodeURIComponent).join("/");
