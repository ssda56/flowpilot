export const STATUS_TAG: Record<string, { label: string; color: string }> = {
  pending_manager: { label: '待主管审批', color: 'processing' },
  pending_hr: { label: '待 HR 审批', color: 'geekblue' },
  approved: { label: '已通过', color: 'success' },
  rejected: { label: '已驳回', color: 'error' },
  withdrawn: { label: '已撤回', color: 'default' },
  terminated: { label: '已终止', color: 'volcano' },
};
