import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "DataMind-Harness - 智能 BI 与数据科学 Agent",
  description: "基于 Harness Engineering 控制流治理架构的企业级自愈型智能 BI、NL2SQL 与生成式可视化工作台",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN" className="h-full antialiased" suppressHydrationWarning>
      <body className="min-h-full flex flex-col">{children}</body>
    </html>
  );
}
