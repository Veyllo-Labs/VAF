'use client';
// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/**
 * VAF Memory System - Main Page
 * 
 * Features:
 * - Interactive memory graph visualization
 * - RAG-powered query interface
 * - Memory creation and management
 * - Real-time graph updates
 */

import React, { useEffect, useState, useCallback } from 'react';
import { useMemoryStore } from '@/components/memory/stores/memoryStore';
import MemoryGraph from '@/components/memory/MemoryGraph';
import MemoryDetailPanel from '@/components/memory/MemoryDetailPanel';
import RagQueryPanel from '@/components/memory/RagQueryPanel';
import {
    Plus, RefreshCw, Brain, Link2,
    ChevronLeft, FileText, Sparkles, X, Tag, AlertTriangle, Link as LinkIcon
} from 'lucide-react';
import { cn } from '@/lib/utils';
import Link from 'next/link';

// Create Memory Modal
function CreateMemoryModal({ 
    isOpen, 
    onClose, 
    onCreate 
}: { 
    isOpen: boolean; 
    onClose: () => void;
    onCreate: (content: string, metadata: { title: string; tags: string[]; type: string }) => Promise<void>;
}) {
    const [content, setContent] = useState('');
    const [title, setTitle] = useState('');
    const [tags, setTags] = useState('');
    const [type, setType] = useState('note');
    const [isCreating, setIsCreating] = useState(false);
    
    const handleSubmit = async (e: React.FormEvent) => {
        e.preventDefault();
        if (!content.trim()) return;
        
        setIsCreating(true);
        await onCreate(content, {
            title: title || content.slice(0, 50),
            tags: tags.split(',').map(t => t.trim()).filter(Boolean),
            type
        });
        setIsCreating(false);
        setContent('');
        setTitle('');
        setTags('');
        setType('note');
        onClose();
    };
    
    if (!isOpen) return null;
    
    return (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4 max-md:p-0">
            <div className="bg-white rounded-2xl shadow-2xl w-full max-w-2xl mx-4 overflow-hidden border border-gray-200 max-h-[90vh] flex flex-col max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0 max-md:mx-0">
                {/* Header per DESIGN 4.4 */}
                <div className="flex items-center justify-between p-6 border-b border-gray-200 bg-gray-50">
                    <div className="flex items-center gap-3">
                        <div className="w-10 h-10 rounded-xl bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center">
                            <Plus className="w-5 h-5 text-white" />
                        </div>
                        <div>
                            <h2 className="text-xl font-bold text-gray-900">Create Memory</h2>
                            <p className="text-sm text-gray-500">Add a new memory to your graph</p>
                        </div>
                    </div>
                    <button
                        onClick={onClose}
                        className="p-2 hover:bg-gray-200 rounded-lg transition-colors"
                        title="Close"
                    >
                        <X className="w-5 h-5 text-gray-500" />
                    </button>
                </div>
                
                <form onSubmit={handleSubmit} className="flex flex-col flex-1 overflow-hidden">
                    <div className="p-6 space-y-4 overflow-y-auto">
                        <div>
                            <label className="block text-sm font-medium text-gray-700 mb-1">
                                Title
                            </label>
                            <input
                                type="text"
                                value={title}
                                onChange={(e) => setTitle(e.target.value)}
                                placeholder="Memory title (optional)"
                                className="w-full px-4 py-3 rounded-xl bg-white border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-transparent"
                            />
                        </div>
                        
                        <div>
                            <label className="block text-sm font-medium text-gray-700 mb-1">
                                Content <span className="text-red-500">*</span>
                            </label>
                            <textarea
                                value={content}
                                onChange={(e) => setContent(e.target.value)}
                                placeholder="Enter the memory content..."
                                rows={8}
                                required
                                className="w-full px-4 py-3 rounded-xl bg-white border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-transparent"
                            />
                        </div>
                        
                        <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
                            <div>
                                <label className="block text-sm font-medium text-gray-700 mb-1">
                                    Tags
                                </label>
                                <input
                                    type="text"
                                    value={tags}
                                    onChange={(e) => setTags(e.target.value)}
                                    placeholder="tag1, tag2, tag3"
                                    className="w-full px-4 py-3 rounded-xl bg-white border border-gray-300 text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-gray-400 focus:border-transparent"
                                />
                            </div>
                            <div>
                                <label className="block text-sm font-medium text-gray-700 mb-1">
                                    Type
                                </label>
                                <select
                                    value={type}
                                    onChange={(e) => setType(e.target.value)}
                                    className="w-full h-10 px-4 bg-white border border-gray-200 rounded-lg text-sm text-gray-700 focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                                >
                                    <option value="note">Note</option>
                                    <option value="document">Document</option>
                                    <option value="code">Code</option>
                                    <option value="conversation">Conversation</option>
                                    <option value="knowledge">Knowledge</option>
                                </select>
                            </div>
                        </div>
                    </div>
                    
                    {/* Footer per DESIGN 4.4 */}
                    <div className="flex items-center justify-between p-6 border-t border-gray-200 bg-gray-50">
                        <button
                            type="button"
                            onClick={onClose}
                            className="text-gray-600 hover:bg-gray-200 px-4 py-2 rounded-lg transition-colors"
                        >
                            Cancel
                        </button>
                        <button
                            type="submit"
                            disabled={!content.trim() || isCreating}
                            className="bg-gray-900 hover:bg-gray-800 text-white px-6 py-2 rounded-lg font-medium disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2 transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                        >
                            {isCreating ? (
                                <>
                                    <RefreshCw className="w-4 h-4 animate-spin" />
                                    Creating...
                                </>
                            ) : (
                                <>
                                    <Plus className="w-4 h-4" />
                                    Create Memory
                                </>
                            )}
                        </button>
                    </div>
                </form>
            </div>
        </div>
    );
}

// Tag Links Modal - manage tag connections (A↔B syncs all memories)
function TagLinksModal({
    isOpen,
    onClose,
    tagLinks,
    error,
    onRefresh,
    onCreate,
    onRemove,
}: {
    isOpen: boolean;
    onClose: () => void;
    tagLinks: { tag_a: string; tag_b: string }[];
    error: string | null;
    onRefresh: () => Promise<void>;
    onCreate: (tagA: string, tagB: string) => Promise<{ memories_synced: number } | null>;
    onRemove: (tagA: string, tagB: string) => Promise<boolean>;
}) {
    const [tagA, setTagA] = useState('');
    const [tagB, setTagB] = useState('');
    const [isCreating, setIsCreating] = useState(false);
    // The page's own error line lies behind this dialog, so a refused link or removal says why in here.
    const [refused, setRefused] = useState(false);

    useEffect(() => {
        setRefused(false);
        if (isOpen) onRefresh();
    }, [isOpen, onRefresh]);

    const handleCreate = async (e: React.FormEvent) => {
        e.preventDefault();
        const a = tagA.trim().toLowerCase();
        const b = tagB.trim().toLowerCase();
        if (!a || !b || a === b) return;
        setIsCreating(true);
        const result = await onCreate(a, b);
        setIsCreating(false);
        setRefused(!result);
        if (result) {
            setTagA('');
            setTagB('');
            onRefresh();
        }
    };

    if (!isOpen) return null;

    return (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 backdrop-blur-sm p-4 max-md:p-0">
            <div className="bg-white rounded-2xl shadow-2xl w-full max-w-md max-h-[90vh] flex flex-col overflow-hidden border border-gray-200 max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0">
                <div className="flex items-center justify-between p-4 border-b border-gray-200 bg-gray-50">
                    <div className="flex items-center gap-3">
                        <div className="w-10 h-10 rounded-xl bg-purple-100 flex items-center justify-center">
                            <LinkIcon className="w-5 h-5 text-purple-600" />
                        </div>
                        <div>
                            <h2 className="text-lg font-bold text-gray-900">Tag Links</h2>
                            <p className="text-xs text-gray-500">Linked tags sync automatically</p>
                        </div>
                    </div>
                    <button onClick={onClose} className="p-2 hover:bg-gray-200 rounded-lg">
                        <X className="w-5 h-5 text-gray-500" />
                    </button>
                </div>
                <div className="p-4 space-y-4 overflow-y-auto max-md:flex-1">
                    <form onSubmit={handleCreate} className="flex gap-2">
                        <input
                            type="text"
                            value={tagA}
                            onChange={(e) => setTagA(e.target.value)}
                            placeholder="Tag A"
                            className="flex-1 min-w-0 px-3 py-2 rounded-lg border border-gray-300 text-sm"
                        />
                        <span className="self-center text-gray-400">↔</span>
                        <input
                            type="text"
                            value={tagB}
                            onChange={(e) => setTagB(e.target.value)}
                            placeholder="Tag B"
                            className="flex-1 min-w-0 px-3 py-2 rounded-lg border border-gray-300 text-sm"
                        />
                        <button
                            type="submit"
                            disabled={!tagA.trim() || !tagB.trim() || tagA.trim().toLowerCase() === tagB.trim().toLowerCase() || isCreating}
                            className="px-4 py-2 bg-purple-600 hover:bg-purple-700 text-white text-sm font-medium rounded-lg disabled:opacity-50"
                        >
                            Link
                        </button>
                    </form>
                    {refused && error && (
                        <p role="alert" className="text-sm text-red-600">{error}</p>
                    )}
                    <p className="text-xs text-gray-500">
                        Or drag from one tag node to another in the graph.
                    </p>
                    <div>
                        <h3 className="text-sm font-medium text-gray-700 mb-2">Current links</h3>
                        {tagLinks.length === 0 ? (
                            <p className="text-sm text-gray-500">No tag links yet.</p>
                        ) : (
                            <ul className="space-y-1">
                                {tagLinks.map((l, i) => (
                                    <li key={i} className="flex items-center justify-between py-1.5 px-2 rounded hover:bg-gray-50">
                                        <span className="text-sm min-w-0 break-words">#{l.tag_a} ↔ #{l.tag_b}</span>
                                        <button
                                            type="button"
                                            onClick={async () => setRefused(!(await onRemove(l.tag_a, l.tag_b)))}
                                            className="ml-2 shrink-0 text-xs text-red-600 hover:text-red-800"
                                        >
                                            Remove
                                        </button>
                                    </li>
                                ))}
                            </ul>
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
}

// Stats Badge Component (DESIGN: standard card / meta text)
function StatsBadge({ label, value, icon: Icon }: { label: string; value: number | string; icon: React.ElementType }) {
    return (
        <div className="flex items-center gap-2 px-3 py-1.5 bg-white rounded-xl border border-gray-200 shadow-sm">
            <Icon className="w-4 h-4 text-gray-500" />
            <span className="text-xs text-gray-500">{label}:</span>
            <span className="text-sm font-medium text-gray-900">{value}</span>
        </div>
    );
}

export default function MemoryPage() {
    const {
        edges,
        stats,
        error,
        isLoading,
        fetchGraph,
        fetchStats,
        createMemory,
        fetchTagLinks,
        createTagLink,
        removeTagLink,
        selectedNodeId,
        clearError,
    } = useMemoryStore();
    
    const [showCreateModal, setShowCreateModal] = useState(false);
    const [showTagLinksModal, setShowTagLinksModal] = useState(false);
    const [tagLinks, setTagLinks] = useState<{ tag_a: string; tag_b: string }[]>([]);
    // One function for the page's lifetime: the open dialog loads the links again whenever it gets a
    // new one, and every load draws the page anew.
    const refreshTagLinks = useCallback(async () => setTagLinks(await fetchTagLinks()), [fetchTagLinks]);
    const [isInitialized, setIsInitialized] = useState(false);
    const [detailsExpanded, setDetailsExpanded] = useState(true);
    const [showTagConnections, setShowTagConnections] = useState(true);

    // When a tag node is selected, expand the detail panel so "Memories with this tag" list is visible
    // Tag node ids are always "tag-<tag>" and chat node ids "chat-<session id>"
    // (vaf/memory/graph.py); memory ids are UUIDs, so the prefixes cannot collide -
    // and unlike a nodes lookup it still holds when a refetch dropped the node.
    // Both hubs are header + stats + one button, so both take the short panel.
    const isTagSelected = !!(selectedNodeId?.startsWith('tag-') || selectedNodeId?.startsWith('chat-'));
    useEffect(() => {
        if (isTagSelected) setDetailsExpanded(true);
    }, [isTagSelected]);
    
    // Initialize on mount
    useEffect(() => {
        const init = async () => {
            await Promise.all([fetchGraph(), fetchStats()]);
            setIsInitialized(true);
        };
        init();
    }, [fetchGraph, fetchStats]);
    
    const handleCreateMemory = async (
        content: string, 
        metadata: { title: string; tags: string[]; type: string }
    ) => {
        await createMemory(content, metadata);
    };
    
    const handleRefresh = async () => {
        await Promise.all([fetchGraph(), fetchStats()]);
    };
    
    return (
        <div className="h-screen bg-gray-50 flex flex-col overflow-hidden">
            {/* Header */}
            <header className="bg-white border-b border-gray-200 shrink-0 z-40">
                <div className="px-4 py-3">
                    <div className="flex items-center justify-between">
                        <div className="flex items-center gap-4">
                            <Link 
                                href="/"
                                className="flex items-center gap-2 text-gray-600 hover:text-gray-900"
                            >
                                <ChevronLeft className="w-5 h-5" />
                                <span className="text-sm">Back</span>
                            </Link>
                            <div className="h-6 w-px bg-gray-200" />
                            <div className="flex items-center gap-2">
                                <div className="w-10 h-10 rounded-xl bg-gray-900 dark:bg-[#2e2e2e] flex items-center justify-center">
                                    <Brain className="w-5 h-5 text-white" />
                                </div>
                                <h1 className="text-xl font-bold text-gray-800">
                                    Memory System
                                </h1>
                            </div>
                        </div>
                        
                        <div className="flex items-center gap-3">
                            {/* Stats */}
                            {stats && (
                                <div className="hidden md:flex items-center gap-2">
                                    <StatsBadge label="Memories" value={stats.memories} icon={FileText} />
                                    <StatsBadge label="Chunks" value={stats.chunks} icon={Sparkles} />
                                    <StatsBadge label="Connections" value={edges.length} icon={Link2} />
                                </div>
                            )}
                            
                            {/* Actions */}
                            {/* Tag Links */}
                            <button
                                onClick={() => setShowTagLinksModal(true)}
                                className="flex items-center gap-2 px-3 py-2 rounded-lg transition-colors border border-gray-200 bg-white text-gray-600 hover:bg-gray-50"
                                title="Manage tag links"
                            >
                                <LinkIcon className="w-4 h-4" />
                                <span className="hidden sm:inline text-sm font-medium">Link Tags</span>
                            </button>
                            {/* Tag Connections Toggle */}
                            <button
                                onClick={() => setShowTagConnections(!showTagConnections)}
                                className={cn(
                                    'flex items-center gap-2 px-3 py-2 rounded-lg transition-colors border',
                                    showTagConnections
                                        ? 'bg-purple-50 border-purple-200 text-purple-700'
                                        : 'bg-white border-gray-200 text-gray-500 hover:bg-gray-50'
                                )}
                                title={showTagConnections ? 'Hide tag connections' : 'Show tag connections'}
                            >
                                <Tag className="w-4 h-4" />
                                <span className="hidden sm:inline text-sm font-medium">Tags</span>
                            </button>

                            <button
                                onClick={handleRefresh}
                                disabled={isLoading}
                                className="p-2 hover:bg-gray-100 rounded-lg transition-colors text-gray-500 hover:text-gray-700 disabled:opacity-50"
                                title="Refresh"
                            >
                                <RefreshCw className={cn('w-5 h-5', isLoading && 'animate-spin')} />
                            </button>

                            <button
                                onClick={() => setShowCreateModal(true)}
                                className="flex items-center gap-2 px-4 py-2 bg-gray-900 hover:bg-gray-800 text-white font-medium rounded-lg transition-colors dark:bg-[#e6e6e6] dark:text-[#181818] dark:hover:bg-[#f5f5f5] dark:shadow-none"
                            >
                                <Plus className="w-4 h-4" />
                                <span className="hidden sm:inline">New Memory</span>
                            </button>
                        </div>
                    </div>
                </div>
            </header>
            
            {/* Error Banner (DESIGN: status error) */}
            {error && (
                <div className="bg-red-100 border-b border-red-500 px-4 py-3 shrink-0">
                    <div className="max-w-screen-2xl mx-auto flex items-center justify-between">
                        <div className="flex items-center gap-2 text-red-600">
                            <AlertTriangle className="w-5 h-5 flex-shrink-0" />
                            <span className="text-sm">{error}</span>
                        </div>
                        <button
                            onClick={clearError}
                            className="text-red-600 hover:text-red-800 text-sm font-medium"
                        >
                            Dismiss
                        </button>
                    </div>
                </div>
            )}
            
            {/* Main Content: Graph on the left, Memory Search on the right */}
            <main className="flex-1 w-full p-4 overflow-hidden">
                <div className="flex flex-col lg:flex-row gap-4 h-full">
                    {/* Graph - takes the remaining space. Hidden on mobile (< lg): there the
                        search/detail view is the main view (view + edit), and two stacked h-full
                        columns would overlap or get cut off. */}
                    <div className="flex-1 min-w-0 h-full max-lg:hidden">
                        <MemoryGraph
                            className="h-full"
                            showTagConnections={showTagConnections}
                            onNodeSelect={(id) => {
                                // Selection handled by store
                            }}
                        />
                    </div>
                    
                    {/* Right Panel - fixed width, anchored to the right edge */}
                    <div className="lg:w-[420px] lg:flex-shrink-0 flex flex-col gap-4 h-full overflow-hidden">
                        <RagQueryPanel 
                            className="flex-1 min-h-0"
                            onSourceClick={(memoryId) => {
                                // Highlight and select in graph
                            }}
                        />
                        {selectedNodeId && (
                            <MemoryDetailPanel 
                                className={cn(
                                    "shrink-0 flex flex-col transition-all duration-300",
                                    // Tag details are header + stats + one button:
                                    // they shrink so the tag's memory list above
                                    // actually gains the room this move is for.
                                    detailsExpanded
                                        ? (isTagSelected ? "h-[38%]" : "h-[60%]")
                                        : "h-[52px]"
                                )}
                                onToggleExpand={setDetailsExpanded}
                                onClose={() => setDetailsExpanded(true)}
                            />
                        )}
                    </div>
                </div>
            </main>
            
            {/* Create Memory Modal */}
            <CreateMemoryModal
                isOpen={showCreateModal}
                onClose={() => setShowCreateModal(false)}
                onCreate={handleCreateMemory}
            />
            {/* Tag Links Modal */}
            <TagLinksModal
                isOpen={showTagLinksModal}
                onClose={() => setShowTagLinksModal(false)}
                tagLinks={tagLinks}
                error={error}
                onRefresh={refreshTagLinks}
                onCreate={async (a, b) => {
                    const r = await createTagLink(a, b);
                    return r;
                }}
                onRemove={async (a, b) => {
                    const removed = await removeTagLink(a, b);
                    if (removed) await refreshTagLinks();
                    return removed;
                }}
            />
        </div>
    );
}
