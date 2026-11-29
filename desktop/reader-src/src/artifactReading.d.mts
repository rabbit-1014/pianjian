export type ReadingArtifact = {file_id: string; name: string; size: number; sha256: string; media_type: string; download_url: string}
export function artifactDownloadPath(jobId: string, artifact: ReadingArtifact): string | null
export function readArtifactMarkdown(job: {job_id: string; result: {markdown: string}; artifacts?: ReadingArtifact[]}, fetchArtifact?: typeof fetch, crypto?: Crypto): Promise<{markdown: string; notice: string; artifactBacked: boolean}>
