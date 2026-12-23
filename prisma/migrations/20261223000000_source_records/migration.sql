-- CreateTable
CREATE TABLE "SourceRecord" (
    "workspaceId" TEXT NOT NULL,
    "kind" TEXT NOT NULL,
    "sourceKey" TEXT NOT NULL,
    "provider" TEXT NOT NULL,
    "companyId" TEXT,
    "targetId" TEXT,
    "payload" JSONB NOT NULL,
    "importedAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "SourceRecord_pkey" PRIMARY KEY ("workspaceId","kind","sourceKey")
);

-- CreateIndex
CREATE INDEX "SourceRecord_workspaceId_provider_kind_idx" ON "SourceRecord"("workspaceId", "provider", "kind");

-- CreateIndex
CREATE INDEX "SourceRecord_workspaceId_companyId_idx" ON "SourceRecord"("workspaceId", "companyId");

-- AddForeignKey
ALTER TABLE "SourceRecord" ADD CONSTRAINT "SourceRecord_workspaceId_fkey" FOREIGN KEY ("workspaceId") REFERENCES "Workspace"("id") ON DELETE CASCADE ON UPDATE CASCADE;
