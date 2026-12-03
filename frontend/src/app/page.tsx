import { StatusBar } from "@/components/StatusBar/StatusBar";
import { StudyWorkspace } from "@/components/StudyWorkspace/StudyWorkspace";
import styles from "./page.module.css";

export default function Home() {
  return (
    <div className={styles.shell}>
      <header className={styles.header}>
        <h1 className={styles.title}>Local Second Brain</h1>
        <p className={styles.subtitle}>
          내 아침 글과 스터디 노트를 로컬 모델이 읽습니다. 원본은 내가 쓴 MD 파일이고, 처리는 내 기기 안에서 끝납니다.
        </p>
      </header>

      <main className={styles.main}>
        <StudyWorkspace />
      </main>

      <StatusBar />
    </div>
  );
}
