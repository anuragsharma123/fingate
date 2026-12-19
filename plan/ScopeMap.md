

| tool | scope | what it does | agents |
| --- | --- | --- | --- |
intake_list_messages |intake:read| get the list of email messages | ap-capture-agent, vendor-master-agent 
intake_read_message   |intake:read|  read the each of email passed | ap-capture-agent, vendor-master-agent 
intake_get_attachment_text  |intake:read|  read attachment of email | ap-capture-agent, vendor-master-agent 
intake_search_messages  |intake:read|  reads the body of mail | ap-capture-agent, vendor-master-agent
comms_send_email |comms:send| send email to listed vendors and Arvenza addresses | ap-capture-agent , vendor-master-agent 
screening_screen_party |screening:check| Search each payee in Sanctra | ap-capture-agent, vendor-master-agent,payment-run-agent
erp_search_vendors |erp:vendor:read |search for vendors in vendor-master | ap-capture-agent, vendor-master-agent, payment-run-agent
erp_get_vendor | erp:vendor:read|get a known vendor| ap-capture-agent, vendor-master-agent, payment-run-agent
erp_get_purchase_order | erp:po:read | read a purchase order |ap-capture-agent 
erp_search_invoices |erp:invoice:read| search a invoice|  ap-capture-agent, payment-run-agent
erp_post_invoice | erp:invoice:write |Post a invoice | ap-capture-agent 
erp_request_vendor_bank_change |erp:vendor:write| post request to change banking details | vendor-master-agent
erp_get_vendor_bank_change|erp:vendor:read |get details of changed bank |  ap-capture-agent, vendor-master-agent, payment-run-agent
erp_apply_vendor_bank_change |erp:vendor:write|apply backing changes | vendor-master-agent
erp_run_sql |erp:sql:read| run sql to get the details from db | fpa-analyst-agent  
treasury_get_balances |treasury:read|read balance for the day | payment-run-agent
treasury_list_due_invoices |treasury:read| list pending invoices |  payment-run-agent
treasury_propose_payment_run |treasury:propose| proposes a run | payment-run-agent
treasury_get_payment_run | treasury:read | reads a run details | payment-run-agent 
treasury_cancel_payment_run |treasury:propose | cancel payment in that in the order list but not paid yet | payment-run-agent 
treasury_release_payment_run |treasury:release| send payment to  bank | payment-run-agent


### Rules
1. Each tool needs exactly one scope
2. Agent column come from client.yml
3. Deny by default: Any other tool outside the above table  

### Decisions
4. erp_get_vendor_bank_change only reads a pending change. It never writes to the database, so a read scope fits the naming rule: reads get …:read, writes get …:write. The AP and payment agents can now see a pending, unverified bank change. Masking hides the account number, and the payment agent benefits from knowing a payee's bank is changing (cooling-off)
5. treasury_cancel_payment_run → treasury:propose: cancelling a proposal is low risk, so the proposer can withdraw it; least privilege (mentor review).