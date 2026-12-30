"use client";
import {AdminModal,ModalHeader,ModalBody,ModalFooter} from '@/features/shared/admin-modal';
import {Button} from '@/components/ui/button';

export type SupplierDeletionPreview={organization:{id:string;name:string;is_supplier:boolean;is_buyer:boolean};counts:Record<string,number>;permanently_deleted:string[];retained:string[];requires_exact_name:boolean};
export type SupplierDeletionItem={id:string;preview?:SupplierDeletionPreview;previewError?:string;exactName:string};

export function SupplierDeletionModal({open,busy,loading,items,reason,error,onReasonChange,onExactNameChange,onCancel,onConfirm,t}:{open:boolean;busy:boolean;loading:boolean;items:SupplierDeletionItem[];reason:string;error:string;onReasonChange:(value:string)=>void;onExactNameChange:(id:string,value:string)=>void;onCancel:()=>void;onConfirm:()=>void;t:(value:string)=>string}){
 const valid=!loading&&!busy&&items.length>0&&items.every(item=>item.preview)&&reason.trim().length>=4&&items.every(item=>item.exactName===item.preview?.organization.name);
 return <AdminModal open normalize={false} size="lg" className="live-dialog supplier-deletion-dialog" busy={busy} preventDismiss={busy} onRequestClose={onCancel} aria-labelledby="supplier-deletion-title">
  <ModalHeader onClose={onCancel} disabled={busy}><h2 id="supplier-deletion-title">Permanently delete supplier?</h2></ModalHeader>
  <ModalBody><div className="live-form"><p><strong>This action permanently removes the supplier and its eligible associated records from Procumaterial. Historical procurement records that must be retained will be preserved according to retention rules. This action cannot be undone.</strong></p>
   {loading?<p>Loading deletion preview...</p>:items.map(item=><section key={item.id}><h3>{item.preview?.organization.name||item.id}</h3>{item.preview?<><p>{Object.entries(item.preview.counts).map(([key,value])=>`${key}: ${value}`).join(' · ')}</p><p>Permanently deleted: {item.preview.permanently_deleted.join(', ')}</p><p>Retained: {item.preview.retained.join(', ')}</p><label className="field">Type the exact supplier name<input value={item.exactName} onChange={event=>onExactNameChange(item.id,event.target.value)} /></label></>:<p role="alert">{item.previewError}</p>}</section>)}
   <label className="field">Deletion reason (required)<textarea minLength={4} value={reason} onChange={event=>onReasonChange(event.target.value)} /></label>{error&&<p role="alert">{error}</p>}
  </div></ModalBody><ModalFooter><Button type="button" variant="outline" disabled={busy} onClick={onCancel}>Cancel</Button><Button type="button" variant="destructive" disabled={!valid} onClick={onConfirm}>{busy?'Deleting...':'Permanently Delete'}</Button></ModalFooter>
 </AdminModal>;
}
