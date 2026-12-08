import json
from io import BytesIO

from django.contrib.auth.decorators import login_required
from django.contrib.sites import requests
from django.core import signing
from django.core.paginator import Paginator, PageNotAnInteger, EmptyPage
from django.core.signing import Signer
from django.db.models import Q, OuterRef, Exists
from django.http import HttpResponseBadRequest, JsonResponse, HttpResponse, FileResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.utils.dateparse import parse_date
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET

from .models import UserList, UserRole, FieldMaster, FieldMasterValue, MenuItem, DynamicFormData, LeadTable, ZoneTable, \
    SalesInfoTable, HistorySalesInfo, HistoryLead, BrandTable, CallDisposition, SalesContact, TBLFollowUp, SalesVOC,SalesDiaryCounter,AlphaCallWebhook
from .views import render_menu
from django.contrib.auth.models import User
from django.contrib import messages
from django.core.mail import EmailMultiAlternatives
from django.conf import settings
from datetime import datetime


@login_required
def sales_user(request):
    # Render Menu
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    # Use email-based matching instead of user FK
    try:
        user_obj = UserList.objects.get(email_id=request.user.email, user_role='Sales')
    except UserList.DoesNotExist:
        return render(request, 'crmapp/sales.html', {
            'menu_html': menu_html,
            'leads': [],
            'zones': [],
            'error': "You are not authorized to view sales leads."
        })

    # Filter leads assigned to this sales user's email
    leads = LeadTable.objects.filter(seller_email_id=user_obj.email_id).order_by('-created_at')

    # Optional: Date filter
    query = request.GET.get('query')
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')

    # Apply date filters
    if start_date:
        leads = leads.filter(lead_date__gte=parse_date(start_date))
    if end_date:
        leads = leads.filter(lead_date__lte=parse_date(end_date))

    if query:
        leads = leads.filter(
            Q(customer_name__icontains=query) |
            Q(calling_number__icontains=query) |
            Q(enquiry_type__icontains=query) |
            Q(enquiry_source__icontains=query)
        )

    # Apply pagination
    paginator = Paginator(leads, 10)  # 10 leads per page
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # Zone list for filter dropdowns
    zones = ZoneTable.objects.values_list('zone', flat=True).distinct()

    return render(request, 'crmapp/sales.html', {
        'menu_html': menu_html,
        'leads': page_obj,
        'zones': zones,
        'paginator': paginator,
        'page_obj': page_obj,
    })


def sales_get_data(request):
    encrypted_data = request.GET.get('data')
    if not encrypted_data:
        message = "Missing encrypted data in the URL."
        return render(request, 'crmapp/sales_get_data.html', {'message': message})

    try:
        data = signing.loads(encrypted_data)
        uid = data.get('uid')
        email = data.get('email')
    except signing.BadSignature:
        message = "Invalid or tampered URL."
        return render(request, 'crmapp/sales_get_data.html', {'message': message})

    # Validate presence of uid and email
    if not uid:
        return render(request, 'crmapp/sales_get_data.html', {'message': "UID is missing in the encrypted data."})

    # if not email:
    #     return render(request, 'crmapp/sales_get_data.html', {'message': "Email is missing in the encrypted data."})

    # Query only if both uid and email are present
    lead = LeadTable.objects.filter(id=uid).first()

    if not lead:
        message = "No matching lead found for the given ID and email."
        return render(request, 'crmapp/sales_get_data.html', {'message': message})

    sales_info = SalesInfoTable.objects.filter(lead_table=lead).first()


    return render(request, 'crmapp/sales_get_data.html', {'lead': lead, 'sales': sales_info})

@csrf_exempt
def update_sales_info(request):
    if request.method == 'POST':
        lead_id = request.POST.get('lead_id')
        lead = get_object_or_404(LeadTable, id=lead_id)

        sales_info, created = SalesInfoTable.objects.get_or_create(lead_table=lead)

        sales_info.sale_mt = request.POST.get('sale_mt')
        sales_info.sale_inr = request.POST.get('sale_inr')
        sales_info.sale_team_remarks = request.POST.get('sale_team_remarks')
        sales_info.lead_status = request.POST.get('lead_status')
        sales_info.cc_final_remarks_reformat = request.POST.get('cc_final_remarks_reformat')
        sales_info.lead_category = request.POST.get('lead_category')
        sales_info.product = request.POST.get('product')
        sales_info.product_value = request.POST.get('product_value')

        posted_status = (request.POST.get('status') or '').lower()

        sales_info.sales_person_status = posted_status

        # 2️⃣ Decide NEW value for 'status'
        if posted_status.startswith("closed"):
            sales_info.status = "Closed"
        else:
            sales_info.status = "Pending"

        #sales_info.status = request.POST.get('status')

        # ✅ Only assign user if authenticated
        # if created and request.user.is_authenticated:
        #     sales_info.created_by = request.user
        # if request.user.is_authenticated:
        #     sales_info.updated_by = request.user

        sales_info.save()

        # Save to history table (optional: add created_by if needed)
        HistorySalesInfo.objects.create(
            lead_table=sales_info,
            sale_mt=sales_info.sale_mt,
            sale_inr=sales_info.sale_inr,
            sale_team_remarks=sales_info.sale_team_remarks,
            lead_status=sales_info.lead_status,
            cc_final_remarks_reformat=sales_info.cc_final_remarks_reformat,
            lead_category=sales_info.lead_category,
            product=sales_info.product,
            product_value=sales_info.product_value,
            sales_person_status=sales_info.sales_person_status,
            status=sales_info.status,
        )

        # ✅ Encrypt and redirect
        encrypted_data = signing.dumps({
            'uid': lead.id,
            'email': lead.seller_email_id
        })

        return redirect(f'/sales_get_data/?data={encrypted_data}')

    return redirect('dashboard')

from django.utils import timezone
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
@login_required
def lead_detail(request, lead_id=None, source_id=None):
    state = request.GET.get('state', '')
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    # enquiry_sources = [
    #     "ChatBot", "Exhibition", "GetDistributor", "Inbound", "IndiaMart", "Mail", "Meta",
    #     "Plantix", "TradeIndia", "WebScraping", "WebSite", "Other"
    # ]

    source_id = request.GET.get('source_id')
    dialer_lead_id = request.GET.get('lead_id')

    try:
        if source_id:
            final_lead_id = int(source_id)
        elif lead_id:
            final_lead_id = int(lead_id)
        else:
            return HttpResponse("No lead id provided", status=400)
    except ValueError:
        return HttpResponse("Invalid lead id", status=400)

    lead = get_object_or_404(LeadTable, id=final_lead_id)

    if dialer_lead_id:
        if lead.dialer_lead_id != dialer_lead_id:
            lead.dialer_lead_id = dialer_lead_id
            lead.save(update_fields=['dialer_lead_id'])

    payload = {'uid': lead.id, 'email': lead.seller_email_id}
    encrypted_data = signing.dumps(payload)
    secure_url = request.build_absolute_uri(f"/sales_get_data/?data={encrypted_data}")

    # 🔹 Paginate Lead History
    lead_history_qs = HistoryLead.objects.filter(lead_table_id=final_lead_id).order_by('-created_at')
    page_lead = request.GET.get('page_lead')

    paginator_lead = Paginator(lead_history_qs, 5)
    try:
        lead_history = paginator_lead.page(page_lead)
    except PageNotAnInteger:
        lead_history = paginator_lead.page(1)
    except EmptyPage:
        lead_history = paginator_lead.page(paginator_lead.num_pages)

    # 🔹 Sales Info (not paginated because it's one-to-one)
    sales_info = SalesInfoTable.objects.filter(lead_table=lead).first()

    # 🔹 Paginate Sales History
    sales_history_qs = HistorySalesInfo.objects.filter(lead_table=sales_info) if sales_info else []
    page_sales = request.GET.get('page_sales')
    paginator_sales = Paginator(sales_history_qs, 10)
    try:
        sales_history = paginator_sales.page(page_sales)
    except PageNotAnInteger:
        sales_history = paginator_sales.page(1)
    except EmptyPage:
        sales_history = paginator_sales.page(paginator_sales.num_pages)

        # 🔹 Brand/Product/SubProduct Dropdown Data
    brand_data_qs = BrandTable.objects.all().values('brand', 'product_types', 'sub_product_types')
    brand_data = list(brand_data_qs)  # Convert queryset to list of dicts
    brands = sorted(set(item['brand'] for item in brand_data if item['brand']))  # Unique brands

    # Get call disposition data
    call_dispositions_qs = CallDisposition.objects.all().values('type', 'sub_type', 'sub_sub_type')
    call_dispositions = list(call_dispositions_qs)  # to use in JS

    # lead = get_object_or_404(LeadTable, id=lead_id)
    state = lead.state

    sales_contacts = SalesContact.objects.filter(state__iexact=state).values(
        'city_custom', 'l1_name', 'l1_mail', 'l1_mobile'
    )

    # Convert to list if needed
    sales_contacts = list(sales_contacts)

    # Fetch follow-up history for this lead
    followup_qs = TBLFollowUp.objects.filter(lead_table=lead).all()
    page_followup = request.GET.get('page_followup')

    paginator_followup = Paginator(followup_qs, 5)  # Show 5 per page
    try:
        followup_history = paginator_followup.page(page_followup)
    except PageNotAnInteger:
        followup_history = paginator_followup.page(1)
    except EmptyPage:
        followup_history = paginator_followup.page(paginator_followup.num_pages)

    now = timezone.now()

    enquiry_source_mapping = {
        "ChatBot": ["WhatsApp"],
        "Exhibition": ["Exhibition", "MPSO Exhibition", "Poultry Expo", "Rachana Visitors", "Sthapatya Exhibition"],
        "GetDistributor": ["BuyLeads", "Direct Leads"],
        "Inbound": ["Banner", "BTL", "Coupon", "Facebook", "birlanu.com", "IndiaMart SMS", "Info Mail", "Instagram",
                    "SMS", "Word of Mouth", "YouTube"],
        "IndiaMart": ["BuyLeads", "Direct Leads", "IndiaMart Mail"],
        "Mail": ["info@hil.in","Customer Care"],
        "Plantix": ["Direct Leads"],
        "Meta": ["Facebook", "Instagram"],
        "Social": ["ORM"],
        "TradeIndia": ["Direct Leads"],
        "WebScraping": ["Walling Project"],
        "Website": ["Contact", "Pop-up"],
        "Other": [],
        "Project": ["BX1", "BX2", "L&T SuFin", "Tender247", "Birla Pivot"],
        "Website_Google_Ads":["Website"]
    }

    # followup_count = lead.follow_lead_table.count()
    # if lead.sub_calling_status == "Invalid":
    #     # Highest priority: invalid case
    #     lead.lead_closer_status = "invalid_close"
    # else:
    #     # Fallback: use follow-up logic
    #
    #
    #     if followup_count == 0:
    #         lead.lead_closer_status = "pending"
    #     elif 1 <= followup_count <= 4:
    #         lead.lead_closer_status = f"attempted_{followup_count}"
    #     else:
    #         lead.lead_closer_status = "no_response"

    success_count = (
            SalesDiaryCounter.objects
            .filter(lead_id=final_lead_id)
            .values_list("success_count", flat=True)
            .first()
            or 0
    )

    return render(request, 'crmapp/lead_detail.html', {
        'lead': lead,
        'menu_html': menu_html,
        "enquiry_sources": list(enquiry_source_mapping.keys()),
        "enquiry_source_mapping": enquiry_source_mapping,

        'secure_url': secure_url,
        'lead_history': lead_history,
        'sales_info': sales_info,
        'sales_history': sales_history,
        'brands': brands,  # list of brand strings
        'brand_data': brand_data,  # queryset or list of dicts
        'call_dispositions': call_dispositions,
        'sales_contacts': sales_contacts,
        'followup_history': followup_history,
        'current_time': now,
        # 'followup_count': followup_count,
        'success_count': success_count,
    })



def get_zone_data(request):
    pincode = request.GET.get('pincode')

    if not pincode:
        return JsonResponse({'status': 'error', 'message': 'Pincode is required'}, status=400)

    try:
        zone_info = ZoneTable.objects.filter(pincode=pincode).first()

        print(f'SELECT * FROM zone_table WHERE pincode="{pincode}" LIMIT 1;')

        if zone_info:
            state = zone_info.state_ut or ''

            # Fetch sales contacts for the detected state
            sales_contacts = list(
                SalesContact.objects.filter(state__iexact=state).values(
                    'city_custom', 'l1_name', 'l1_mail', 'l1_mobile'
                )
            )

            return JsonResponse({
                'status': 'success',
                'district': zone_info.district or '',
                'state': state,
                'zone': zone_info.zone or '',
                'sales_contacts': sales_contacts,
            })

        else:
            return JsonResponse({'status': 'not_found', 'message': 'No data found for this pincode'})

    except Exception as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=500)




@login_required
def save_follow_up(request, lead_id):
    if request.method == 'POST':
        lead = get_object_or_404(LeadTable, id=lead_id)
        status = request.POST.get('status')
        sub_status = request.POST.get('connection_status')
        sales_person_voc = request.POST.get('sales_person_voc')
        remark = request.POST.get('remark')
        followup_time = request.POST.get('FollowUp_time')
        followup_status= "0" if followup_time else "1"
        follow_up_from = request.POST.get('follow_up')  # should be 'customer' or 'seller'

        TBLFollowUp.objects.create(
            lead_table=lead,
            status=status,
            sub_status=sub_status,
            sales_voc=sales_person_voc,
            remark=remark,
            followup_time=followup_time if followup_time else None,
            followup_status=followup_status,
            follow_up=follow_up_from,
            created_by=request.user,
            updated_by=request.user,
        )
        return JsonResponse({'status': 'success'})
    return JsonResponse({'status': 'error', 'message': 'Invalid request'}, status=400)

import requests
def make_call_api(request):
    user = request.user
    try:
        user_list_entry = UserList.objects.get(user=user)
        username = user_list_entry.username
    except UserList.DoesNotExist:
        return JsonResponse({'error': 'UserList entry not found for current user.'}, status=404)

    number = request.GET.get('number')


    if not number:
        return JsonResponse({'status': 'error', 'message': 'Number is required'})

    # Prepare API parameters
    api_url = "http://192.168.11.6/C2Capi/api_birla.php"
    params = {
        "customer_number": number,
        "agent_user": username,
        "token": "VHJoc2xkZ2dkXjc1MzYzNVVVR2hzZ3M2",
    }

    try:
        response = requests.get(api_url, params=params)
        response_data = response.json()


        return JsonResponse({'status': 'success', 'api_response': response_data})

    except requests.exceptions.RequestException as e:
        return JsonResponse({'status': 'error', 'message': str(e)})
    except ValueError:
        # If response is not JSON
        return JsonResponse({'status': 'error', 'message': 'Invalid response from API'})

import openpyxl
@login_required
def leads_export(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    from_date_str = request.GET.get('from_date')
    to_date_str = request.GET.get('to_date')

    if from_date_str and to_date_str:
        from_date = parse_date(from_date_str)
        to_date = parse_date(to_date_str)

        if not from_date or not to_date:
            return render(request, 'crmapp/leads_export.html', {
                "menu_html": menu_html,
                "error": "Invalid date format."
            })

        from_datetime = datetime.combine(from_date, datetime.min.time())
        to_datetime = datetime.combine(to_date, datetime.max.time())

        leads = HistoryLead.objects.filter(created_at__range=(from_datetime, to_datetime))

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Leads"

        ws.append([
            'ID',
            'Customer Name', 'Customer Type', 'Calling Number', 'Enquiry Type', 'Enquiry Source', 'Sub Enquiry Source',
            'Lead Date', 'Call Date', 'Call Type', 'Calling Status', 'Interested Status',
            'Sub Calling Status', 'Sub Sub Calling Status', 'Select Business', 'Buyer Type',
            'Lead Status', 'Construction Level', 'Name', 'Alternative Number', 'Email ID',
            'Address', 'Landmark', 'Brand', 'Product', 'Sub Product',
            'State', 'District', 'Zone', 'Pincode', 'Agent Name',
            'Order Qty', 'Order Description', 'Order Value', 'Customer Type Select',
            'Registration Status', 'Remark', 'Secure URL', 'Seller Email ID', 'Seller Phone No','Lead Closer Status',
            'Lead Closer Status New',
            'Created By', 'Updated By', 'Created At', 'Updated At'
        ])

        for idx, lead in enumerate(leads, start=1):
            ws.append([
                idx,
                lead.customer_name,
                lead.customer_type,
                lead.calling_number,
                lead.enquiry_type,
                lead.enquiry_source,
                lead.sub_enquiry_source,
                lead.lead_date.strftime('%Y-%m-%d') if lead.lead_date else '',
                lead.call_date.strftime('%Y-%m-%d') if lead.call_date else '',
                lead.call_type,
                lead.calling_status,
                lead.interested_status,
                lead.sub_calling_status,
                lead.sub_sub_calling_status,
                lead.select_bus,
                lead.buyer_type,
                lead.lead_status,
                lead.construction_level,
                lead.name,
                lead.alternative_number,
                lead.email_id,
                lead.address,
                lead.landmark,
                lead.brand,
                lead.product,
                lead.sub_product,
                lead.state,
                lead.district,
                lead.zone,
                lead.pin_code,
                str(lead.created_by).split('@')[0] if lead.created_by else '',
                lead.order_qty,
                lead.order_description,
                float(lead.order_value) if lead.order_value else '',
                lead.customer_type_select,
                lead.registration_status,
                lead.remark,
                lead.secure_url,
                lead.seller_email_id,
                lead.seller_phone_no,
                lead.lead_closer_status,
                lead.lead_closer_status_new,
                str(lead.created_by) if lead.created_by else '',
                str(lead.updated_by) if lead.updated_by else '',
                lead.created_at.strftime('%Y-%m-%d %H:%M:%S') if lead.created_at else '',
                lead.updated_at.strftime('%Y-%m-%d %H:%M:%S') if lead.updated_at else ''
            ])

        file_stream = BytesIO()
        wb.save(file_stream)
        file_stream.seek(0)

        return FileResponse(
            file_stream,
            as_attachment=True,
            filename='history_leads.xlsx',
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    # No export, show template
    return render(request, 'crmapp/leads_export.html', {
        "menu_html": menu_html
    })

@login_required
def sales_export(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}

    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)

    menu_html = render_menu(None, menu_tree)

    from_date_str = request.GET.get('from_date')
    to_date_str = request.GET.get('to_date')

    if from_date_str and to_date_str:
        from_date = parse_date(from_date_str)
        to_date = parse_date(to_date_str)

        if not from_date or not to_date:
            return render(request, 'crmapp/sales_export.html', {
                "menu_html": menu_html,
                "error": "Invalid date format."
            })

        from_datetime = datetime.combine(
            from_date,
            datetime.min.time()
        )

        to_datetime = datetime.combine(
            to_date,
            datetime.max.time()
        )

        leads = (
            HistorySalesInfo.objects
            .filter(created_at__range=(from_datetime, to_datetime))
            .select_related('lead_table')
            .order_by('id')
        )

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sales Leads"

        # Header row
        ws.append([
            'Unique Lead ID',
            'Sale MT',
            'Sale INR',
            'Sale Team Remarks',
            'Lead Status',
            'CC Final Remarks Reformat',
            'Lead Category',
            'Product',
            'Product Value',
            'Status',
            'Created By',
            'Updated By',
            'Created At',
            'Updated At'
        ])

        # Data rows
        for lead in leads:
            unique_lead_id = (
                str(lead.lead_table.lead_table_id)
                if lead.lead_table else ''
            )

            ws.append([
                unique_lead_id,   # <-- Actual Lead ID
                lead.sale_mt,
                lead.sale_inr,
                lead.sale_team_remarks,
                lead.lead_status,
                lead.cc_final_remarks_reformat,
                lead.lead_category,
                lead.product,
                lead.product_value,
                lead.sales_person_status,
                str(lead.created_by) if lead.created_by else '',
                str(lead.updated_by) if lead.updated_by else '',
                lead.created_at.strftime('%Y-%m-%d %H:%M:%S')
                    if lead.created_at else '',
                lead.updated_at.strftime('%Y-%m-%d %H:%M:%S')
                    if lead.updated_at else ''
            ])

        file_stream = BytesIO()
        wb.save(file_stream)
        file_stream.seek(0)

        return FileResponse(
            file_stream,
            as_attachment=True,
            filename='sales_history_leads.xlsx',
            content_type=(
                'application/vnd.openxmlformats-officedocument.'
                'spreadsheetml.sheet'
            )
        )

    return render(request, 'crmapp/sales_export.html', {
        "menu_html": menu_html
    })

@login_required
def follow_up(request):
    # Build the menu
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        menu_tree.setdefault(item.parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    # Get dates
    from_date_str = request.GET.get('from_date')
    to_date_str = request.GET.get('to_date')

    if from_date_str and to_date_str:
        from_date = parse_date(from_date_str)
        to_date = parse_date(to_date_str)

        if not from_date or not to_date:
            return render(request, 'crmapp/follow_up.html', {
                "menu_html": menu_html,
                "error": "Invalid date format."
            })

        from_datetime = datetime.combine(from_date, datetime.min.time())
        to_datetime = datetime.combine(to_date, datetime.max.time())

        followups = TBLFollowUp.objects.filter(
            created_at__range=(from_datetime, to_datetime)
        )

        # Create workbook
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Follow Ups"

        # Header
        ws.append([
            'ID',
            'Lead ID', 'Status', 'Sub Status', 'Remark', 'Follow Up',
            'Created By', 'Updated By', 'Created At'
        ])

        # Data rows
        for idx, entry in enumerate(followups, start=1):
            ws.append([
                idx,
                str(entry.lead_table.id) if entry.lead_table else '',
                entry.status,
                entry.sub_status,
                entry.remark,
                entry.follow_up,
                entry.created_by.username if entry.created_by else '',
                entry.updated_by.username if entry.updated_by else '',
                entry.created_at.strftime('%Y-%m-%d %H:%M:%S') if entry.created_at else '',
            ])

        # Save to in-memory file
        file_stream = BytesIO()
        wb.save(file_stream)
        file_stream.seek(0)

        return FileResponse(
            file_stream,
            as_attachment=True,
            filename='follow_up_export.xlsx',
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    # Initial load without export
    return render(request, 'crmapp/follow_up.html', {
        "menu_html": menu_html
    })




@login_required
def main_leads_export(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    from_date_str = request.GET.get('from_date')
    to_date_str = request.GET.get('to_date')

    if from_date_str and to_date_str:
        from_date = parse_date(from_date_str)
        to_date = parse_date(to_date_str)

        if not from_date or not to_date:
            return render(request, 'crmapp/leads_export.html', {
                "menu_html": menu_html,
                "error": "Invalid date format."
            })

        from_datetime = datetime.combine(from_date, datetime.min.time())
        to_datetime = datetime.combine(to_date, datetime.max.time())

        leads = LeadTable.objects.filter(created_at__range=(from_datetime, to_datetime))

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Leads"

        ws.append([
            'ID',
            'Unique Id',
            'Customer Name', 'Customer Type', 'Calling Number', 'Enquiry Type', 'Enquiry Source', 'Sub Enquiry Source',
            'Lead Date', 'Call Date', 'Call Type', 'Calling Status', 'Interested Status',
            'Sub Calling Status', 'Sub Sub Calling Status', 'Select Business', 'Buyer Type',
            'Lead Status', 'Construction Level', 'Name', 'Alternative Number', 'Email ID',
            'Address', 'Landmark', 'Brand', 'Product', 'Sub Product',
            'State', 'District', 'Zone', 'Pincode', 'Agent Name',
            'Order Qty', 'Order Description', 'Order Value', 'Customer Type Select',
            'Registration Status', 'Remark', 'Secure URL', 'Sales Officer Email Id', 'Sales Officer Contact Number','Lead Closer Status',
            'Lead Closer Status New',
            'merged Lead Closer Status',
            'Lead Close Date',
            'Final Lead Close Date',
            'Lead Upload Type',
            'Created By', 'Updated By', 'Created At', 'Updated At',

            # --- Sales Info ---
            'Sale MT', 'Sale INR', 'Sale Team Remarks',
            'Sale Lead Status', 'CC Final Remarks',
            'Sale Lead Category', 'Sale Product',
            'Sale Product Value', 'Sale Status'
        ])

        from django.apps import apps
        profile_model = next((m for m in apps.get_models() if {'full_name', 'user_id'} <= {f.attname for f in m._meta.concrete_fields}), None)
        profile_names = dict(profile_model.objects.values_list('user_id', 'full_name')) if profile_model else {}

        for idx, lead in enumerate(leads, start=1):
            sales = SalesInfoTable.objects.filter(lead_table=lead).first()

            if lead.lead_closer_status and lead.lead_closer_status_new:
                merged_status = f"{lead.lead_closer_status} | {lead.lead_closer_status_new}"
            else:
                merged_status = lead.lead_closer_status or lead.lead_closer_status_new

            ws.append([
                idx,
                f"BN{lead.pk}",
                lead.customer_name,
                lead.customer_type,
                lead.calling_number,
                lead.enquiry_type,
                lead.enquiry_source,
                lead.sub_enquiry_source,
                lead.lead_date.strftime('%Y-%m-%d') if lead.lead_date else '',
                lead.call_date.strftime('%Y-%m-%d') if lead.call_date else '',
                lead.call_type,
                lead.calling_status,
                lead.interested_status,
                lead.sub_calling_status,
                lead.sub_sub_calling_status,
                lead.select_bus,
                lead.buyer_type,
                lead.lead_status,
                lead.construction_level,
                lead.name,
                lead.alternative_number,
                lead.email_id,
                lead.address,
                lead.landmark,
                lead.brand,
                lead.product,
                lead.sub_product,
                lead.state,
                lead.district,
                lead.zone,
                lead.pin_code,
                profile_names.get(lead.created_by_id) or (str(lead.created_by).split('@')[0] if lead.created_by else ''),
                lead.order_qty,
                lead.order_description,
                float(lead.order_value) if lead.order_value else '',
                lead.customer_type_select,
                lead.registration_status,
                lead.remark,
                lead.secure_url,
                lead.seller_email_id,
                lead.seller_phone_no,
                lead.lead_closer_status,
                lead.lead_closer_status_new,
                merged_status,
                lead.lead_close_date,
                lead.final_lead_close_date,
                lead.lead_upload_type,
                str(lead.created_by) if lead.created_by else '',
                str(lead.updated_by) if lead.updated_by else '',
                lead.created_at.strftime('%Y-%m-%d %H:%M:%S') if lead.created_at else '',
                lead.updated_at.strftime('%Y-%m-%d %H:%M:%S') if lead.updated_at else '',

                sales.sale_mt if sales else '',
                sales.sale_inr if sales else '',
                sales.sale_team_remarks if sales else '',
                sales.lead_status if sales else '',
                sales.cc_final_remarks_reformat if sales else '',
                sales.lead_category if sales else '',
                sales.product if sales else '',
                sales.product_value if sales else '',
                sales.sales_person_status if sales else '',
            ])

        file_stream = BytesIO()
        wb.save(file_stream)
        file_stream.seek(0)

        return FileResponse(
            file_stream,
            as_attachment=True,
            filename='leads_data.xlsx',
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    # No export, show template
    return render(request, 'crmapp/leads_export.html', {
        "menu_html": menu_html
    })



@login_required
def updated_leads_export(request):
    print("updated_leads_export in=====")
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    from_date_str = request.GET.get('from_date')
    to_date_str = request.GET.get('to_date')

    if from_date_str and to_date_str:
        from_date = parse_date(from_date_str)
        to_date = parse_date(to_date_str)

        if not from_date or not to_date:
            return render(request, 'crmapp/leads_export.html', {
                "menu_html": menu_html,
                "error": "Invalid date format."
            })

        from_datetime = datetime.combine(from_date, datetime.min.time())
        to_datetime = datetime.combine(to_date, datetime.max.time())

        leads = LeadTable.objects.filter(updated_at__range=(from_datetime, to_datetime))

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Leads"

        ws.append([
            'ID',
            'Unique Id',
            'Customer Name', 'Customer Type', 'Calling Number', 'Enquiry Type', 'Enquiry Source', 'Sub Enquiry Source',
            'Lead Date', 'Call Date', 'Call Type', 'Calling Status', 'Interested Status',
            'Sub Calling Status', 'Sub Sub Calling Status', 'Select Business', 'Buyer Type',
            'Lead Status', 'Construction Level', 'Name', 'Alternative Number', 'Email ID',
            'Address', 'Landmark', 'Brand', 'Product', 'Sub Product',
            'State', 'District', 'Zone', 'Pincode', 'Agent Name',
            'Order Qty', 'Order Description', 'Order Value', 'Customer Type Select',
            'Registration Status', 'Remark', 'Secure URL', 'Sales Officer Email Id', 'Sales Officer Contact Number','Lead Closer Status',
            'Lead Closer Status New',
            'merged Lead Closer Status',
            'Lead Close Date',
            'Final Lead Close Date',
            'Lead Upload Type',
            'Created By', 'Updated By', 'Created At', 'Updated At',

            # --- Sales Info ---
            'Sale MT', 'Sale INR', 'Sale Team Remarks',
            'Sale Lead Status', 'CC Final Remarks',
            'Sale Lead Category', 'Sale Product',
            'Sale Product Value', 'Sale Status'
        ])

        for idx, lead in enumerate(leads, start=1):
            sales = SalesInfoTable.objects.filter(lead_table=lead).first()

            if lead.lead_closer_status and lead.lead_closer_status_new:
                merged_status = f"{lead.lead_closer_status} | {lead.lead_closer_status_new}"
            else:
                merged_status = lead.lead_closer_status or lead.lead_closer_status_new

            ws.append([
                idx,
                f"BN{lead.pk}",
                lead.customer_name,
                lead.customer_type,
                lead.calling_number,
                lead.enquiry_type,
                lead.enquiry_source,
                lead.sub_enquiry_source,
                lead.lead_date.strftime('%Y-%m-%d') if lead.lead_date else '',
                lead.call_date.strftime('%Y-%m-%d') if lead.call_date else '',
                lead.call_type,
                lead.calling_status,
                lead.interested_status,
                lead.sub_calling_status,
                lead.sub_sub_calling_status,
                lead.select_bus,
                lead.buyer_type,
                lead.lead_status,
                lead.construction_level,
                lead.name,
                lead.alternative_number,
                lead.email_id,
                lead.address,
                lead.landmark,
                lead.brand,
                lead.product,
                lead.sub_product,
                lead.state,
                lead.district,
                lead.zone,
                lead.pin_code,
                str(lead.created_by).split('@')[0] if lead.created_by else '',
                lead.order_qty,
                lead.order_description,
                float(lead.order_value) if lead.order_value else '',
                lead.customer_type_select,
                lead.registration_status,
                lead.remark,
                lead.secure_url,
                lead.seller_email_id,
                lead.seller_phone_no,
                lead.lead_closer_status,
                lead.lead_closer_status_new,
                merged_status,
                lead.lead_close_date,
                lead.final_lead_close_date,
                lead.lead_upload_type,
                str(lead.created_by) if lead.created_by else '',
                str(lead.updated_by) if lead.updated_by else '',
                lead.created_at.strftime('%Y-%m-%d %H:%M:%S') if lead.created_at else '',
                lead.updated_at.strftime('%Y-%m-%d %H:%M:%S') if lead.updated_at else '',

                sales.sale_mt if sales else '',
                sales.sale_inr if sales else '',
                sales.sale_team_remarks if sales else '',
                sales.lead_status if sales else '',
                sales.cc_final_remarks_reformat if sales else '',
                sales.lead_category if sales else '',
                sales.product if sales else '',
                sales.product_value if sales else '',
                sales.sales_person_status if sales else '',
            ])

        file_stream = BytesIO()
        wb.save(file_stream)
        file_stream.seek(0)

        return FileResponse(
            file_stream,
            as_attachment=True,
            filename='Updated_leads_data.xlsx',
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    # No export, show template
    return render(request, 'crmapp/leads_export.html', {
        "menu_html": menu_html
    })


##### lead close status export ###


@login_required
def lead_close_status_export(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    from_date_str = request.GET.get('from_date')
    to_date_str = request.GET.get('to_date')

    if from_date_str and to_date_str:
        from_date = parse_date(from_date_str)
        to_date = parse_date(to_date_str)

        if not from_date or not to_date:
            return render(request, 'crmapp/leads_export.html', {
                "menu_html": menu_html,
                "error": "Invalid date format."
            })

        from_datetime = datetime.combine(from_date, datetime.min.time())
        to_datetime = datetime.combine(to_date, datetime.max.time())

        leads = LeadTable.objects.filter(
            updated_at__range=(from_datetime, to_datetime),
            lead_closer_status_new__in=[
                'closed_with_dealership',
                'closed_with_order',
                'closed_with_solution'
            ]
        )

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Leads"

        ws.append([
            'ID',
            'Unique Id',
            'Customer Name', 'Customer Type', 'Calling Number', 'Enquiry Type', 'Enquiry Source', 'Sub Enquiry Source',
            'Lead Date', 'Call Date', 'Call Type', 'Calling Status', 'Interested Status',
            'Sub Calling Status', 'Sub Sub Calling Status', 'Select Business', 'Buyer Type',
            'Lead Status', 'Construction Level', 'Name', 'Alternative Number', 'Email ID',
            'Address', 'Landmark', 'Brand', 'Product', 'Sub Product',
            'State', 'District', 'Zone', 'Pincode', 'Agent Name',
            'Order Qty', 'Order Description', 'Order Value', 'Customer Type Select',
            'Registration Status', 'Remark', 'Secure URL', 'Sales Officer Email Id', 'Sales Officer Contact Number','Lead Closer Status',
            'Lead Closer Status New',
            'merged Lead Closer Status',
            'Lead Close Date',
            'Final Lead Close Date',
            'Lead Upload Type',
            'Created By', 'Updated By', 'Created At', 'Updated At',

            # --- Sales Info ---
            'Sale MT', 'Sale INR', 'Sale Team Remarks',
            'Sale Lead Status', 'CC Final Remarks',
            'Sale Lead Category', 'Sale Product',
            'Sale Product Value', 'Sale Status'
        ])

        for idx, lead in enumerate(leads, start=1):
            sales = SalesInfoTable.objects.filter(lead_table=lead).first()

            if lead.lead_closer_status and lead.lead_closer_status_new:
                merged_status = f"{lead.lead_closer_status} | {lead.lead_closer_status_new}"
            else:
                merged_status = lead.lead_closer_status or lead.lead_closer_status_new

            ws.append([
                idx,
                f"BN{lead.pk}",
                lead.customer_name,
                lead.customer_type,
                lead.calling_number,
                lead.enquiry_type,
                lead.enquiry_source,
                lead.sub_enquiry_source,
                lead.lead_date.strftime('%Y-%m-%d') if lead.lead_date else '',
                lead.call_date.strftime('%Y-%m-%d') if lead.call_date else '',
                lead.call_type,
                lead.calling_status,
                lead.interested_status,
                lead.sub_calling_status,
                lead.sub_sub_calling_status,
                lead.select_bus,
                lead.buyer_type,
                lead.lead_status,
                lead.construction_level,
                lead.name,
                lead.alternative_number,
                lead.email_id,
                lead.address,
                lead.landmark,
                lead.brand,
                lead.product,
                lead.sub_product,
                lead.state,
                lead.district,
                lead.zone,
                lead.pin_code,
                str(lead.created_by).split('@')[0] if lead.created_by else '',
                lead.order_qty,
                lead.order_description,
                float(lead.order_value) if lead.order_value else '',
                lead.customer_type_select,
                lead.registration_status,
                lead.remark,
                lead.secure_url,
                lead.seller_email_id,
                lead.seller_phone_no,
                lead.lead_closer_status,
                lead.lead_closer_status_new,
                merged_status,
                lead.lead_close_date,
                lead.final_lead_close_date,
                lead.lead_upload_type,
                str(lead.created_by) if lead.created_by else '',
                str(lead.updated_by) if lead.updated_by else '',
                lead.created_at.strftime('%Y-%m-%d %H:%M:%S') if lead.created_at else '',
                lead.updated_at.strftime('%Y-%m-%d %H:%M:%S') if lead.updated_at else '',

                sales.sale_mt if sales else '',
                sales.sale_inr if sales else '',
                sales.sale_team_remarks if sales else '',
                sales.lead_status if sales else '',
                sales.cc_final_remarks_reformat if sales else '',
                sales.lead_category if sales else '',
                sales.product if sales else '',
                sales.product_value if sales else '',
                sales.sales_person_status if sales else '',
            ])

        file_stream = BytesIO()
        wb.save(file_stream)
        file_stream.seek(0)

        return FileResponse(
            file_stream,
            as_attachment=True,
            filename='Lead Closed Status.xlsx',
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    # No export, show template
    return render(request, 'crmapp/leads_export.html', {
        "menu_html": menu_html
    })



# @login_required
# def reallocate(request):
#     menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
#     menu_tree = {}
#     for item in menu_items:
#         parent_id = item.parent_id
#         menu_tree.setdefault(parent_id, []).append(item)
#     menu_html = render_menu(None, menu_tree)
#
#     users = User.objects.all()
#     leads = LeadTable.objects.all()
#
#     if request.method == 'POST':
#         from_user_id = request.POST.get('from_user')
#         to_user_id = request.POST.get('to_user')
#         lead_id = request.POST.get('lead_id')
#
#         try:
#             from_user = User.objects.get(id=from_user_id)
#             to_user = User.objects.get(id=to_user_id)
#
#             if lead_id:
#                 # Transfer specific lead
#                 lead = get_object_or_404(LeadTable, id=lead_id, created_by=from_user)
#                 lead.created_by = to_user
#                 lead.lead_action = f"{from_user.get_full_name() or from_user.username} transferred the lead to {to_user.get_full_name() or to_user.username}"
#                 lead.save()
#
#                 # Save history (only lead_action)
#                 HistoryLead.objects.create(
#                     lead_table=lead,
#                     lead_action=lead.lead_action,
#                     created_by=from_user,
#                     updated_by=to_user
#                 )
#
#                 messages.success(
#                     request,
#                     f" Lead {lead.id} successfully reallocated from {from_user.email} to {to_user.email}."
#                 )
#             else:
#                 # Transfer all leads from from_user to to_user
#                 leads_to_update = LeadTable.objects.filter(created_by=from_user)
#                 for lead in leads_to_update:
#                     lead.created_by = to_user
#                     lead.lead_action = f"{from_user.get_full_name() or from_user.username} transferred the lead to {to_user.get_full_name() or to_user.username}"
#                     lead.save()
#
#                     # Save history (only lead_action)
#                     HistoryLead.objects.create(
#                         lead_table=lead,
#                         lead_action=lead.lead_action,
#                         created_by=from_user,
#                         updated_by=to_user
#                     )
#
#                 messages.success(
#                     request,
#                     f" {leads_to_update.count()} leads successfully transferred from {from_user.email} to {to_user.email}."
#                 )
#
#         except User.DoesNotExist:
#             messages.error(request, " One or both users not found.")
#         except LeadTable.DoesNotExist:
#             messages.error(request, " Lead not found or does not belong to selected From User.")
#         except Exception as e:
#             messages.error(request, f" Error: {str(e)}")
#
#         return redirect('reallocate')
#
#     return render(request, 'crmapp/reallocate.html', {
#         'users': users,
#         'leads': leads,
#         'menu_html': menu_html,
#     })

@login_required
def reallocate(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    users = User.objects.all()

    if request.method == 'POST':
        from_user_id = request.POST.get('from_user')
        to_user_id = request.POST.get('to_user')
        lead_id = request.POST.get('lead_id')

        # Filters from POST
        source = request.POST.get("enquiry_source", "")
        mobile = request.POST.get("mobile", "")
        start_date = request.POST.get("start_date", "")
        end_date = request.POST.get("end_date", "")

        # Validate user selections
        if not from_user_id or not to_user_id:
            messages.error(request, "Please select From User and To User.")
            return redirect("reallocate")

        try:
            from_user = User.objects.get(id=from_user_id)
            to_user = User.objects.get(id=to_user_id)
        except User.DoesNotExist:
            messages.error(request, "User not found.")
            return redirect("reallocate")

        # -----------------------------------------------------------------------------------
        # CASE 1 → SINGLE LEAD TRANSFER
        # -----------------------------------------------------------------------------------
        if lead_id:
            try:
                lead = LeadTable.objects.get(id=lead_id)
            except LeadTable.DoesNotExist:
                messages.error(request, "Lead does not exist.")
                return redirect("reallocate")

            if lead.created_by_id != from_user.id:
                messages.error(request, "Selected lead does not belong to this user.")
                return redirect("reallocate")

            # update lead
            lead.created_by = to_user
            lead.lead_action = (
                f"{from_user.get_full_name() or from_user.username} transferred the "
                f"lead to {to_user.get_full_name() or to_user.username}"
            )
            lead.save()

            # save history
            HistoryLead.objects.create(
                lead_table=lead,
                lead_action=lead.lead_action,
                created_by=from_user,
                updated_by=to_user,
            )

            messages.success(request, f"Lead {lead_id} transferred successfully!")
            return redirect("reallocate")

        # -----------------------------------------------------------------------------------
        # CASE 2 → FILTERED MULTIPLE LEAD TRANSFER
        # -----------------------------------------------------------------------------------
        leads_qs = LeadTable.objects.filter(created_by=from_user)

        # Apply filters exactly like the JS filtering
        if source:
            leads_qs = leads_qs.filter(enquiry_source__icontains=source)

        if mobile:
            leads_qs = leads_qs.filter(calling_number__icontains=mobile)

        if start_date and end_date:
            leads_qs = leads_qs.filter(lead_date__range=[start_date, end_date])
        elif start_date:
            leads_qs = leads_qs.filter(lead_date__gte=start_date)
        elif end_date:
            leads_qs = leads_qs.filter(lead_date__lte=end_date)

        # Update filtered leads only
        count = 0
        for lead in leads_qs:
            lead.created_by = to_user
            lead.lead_action = (
                f"{from_user.get_full_name() or from_user.username} transferred the "
                f"lead to {to_user.get_full_name() or to_user.username}"
            )
            lead.save()

            HistoryLead.objects.create(
                lead_table=lead,
                lead_action=lead.lead_action,
                created_by=from_user,
                updated_by=to_user,
            )

            count += 1

        messages.success(request, f"{count} filtered leads transferred successfully!")
        return redirect("reallocate")

    # GET Request
    return render(request, "crmapp/reallocate.html", {"users": users,'menu_html': menu_html,})


@require_GET
def get_voc_options_api(request):
    filtered_qs = SalesVOC.objects.filter(followup_for="sales").values(
        'information_status', 'connection_status', 'sales_person_voc'
    )

    # Return the list of records as-is
    return JsonResponse({
        'status': 'success',
        'records': list(filtered_qs)
    })


@require_GET
def get_customer_voc_options_api(request):
    filtered_qs = SalesVOC.objects.filter(followup_for="customer").values(
        'information_status', 'connection_status', 'sales_person_voc'
    )

    return JsonResponse({
        'status': 'success',
        'records': list(filtered_qs)
    })


@csrf_exempt
def copy_lead(request, lead_id):
    if request.method == "POST":
        try:
            lead = LeadTable.objects.get(id=lead_id)

            # Create a new instance with copied data
            new_lead = LeadTable.objects.create(
                customer_name=lead.customer_name,
                calling_number=lead.calling_number,
                enquiry_type=lead.enquiry_type,
                enquiry_source=lead.enquiry_source,
                lead_date=lead.lead_date,
                created_by=request.user if request.user.is_authenticated else None
            )

            return JsonResponse({'status': 'success', 'new_id': new_lead.id})
        except LeadTable.DoesNotExist:
            return JsonResponse({'status': 'error', 'message': 'Lead not found'})
    else:
        return JsonResponse({'status': 'error', 'message': 'Invalid request method'})



def bulk_upload(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    return render(request, 'crmapp/bulk_upload.html', {
        'menu_html': menu_html,
    })

import pandas as pd
@csrf_exempt
def upload_leads_excel(request):
    if request.method == 'POST' and request.FILES.get('file'):
        excel_file = request.FILES['file']

        try:
            df = pd.read_excel(excel_file)

            success_count = 0
            failed_entries = []

            for _, row in df.iterrows():
                try:
                    lead_id = str(row.get('lead_id', '')).strip()  # Expected to be User ID
                    customer_name = str(row.get('customer_name', '')).strip()
                    customer_type = str(row.get('Campaign_type', '')).strip()
                    calling_number = str(row.get('calling_number', '')).strip()
                    enquiry_type = str(row.get('enquiry_type', '')).strip()
                    enquiry_source = str(row.get('enquiry_source', '')).strip()
                    lead_date_str = row.get('lead_date', None)

                    lead_date = (
                        pd.to_datetime(lead_date_str).date()
                        if not pd.isna(lead_date_str)
                        else None
                    )

                    # Try to get User from lead_id
                    try:
                        user = User.objects.get(id=int(lead_id))
                    except (User.DoesNotExist, ValueError):
                        failed_entries.append({
                            'calling_number': calling_number,
                            'reason': f'User with ID {lead_id} does not exist'
                        })
                        continue

                    # Check for duplicates and block if necessary
                    matching_leads = LeadTable.objects.filter(calling_number=calling_number)

                    block = False
                    for lead in matching_leads:
                        sales_qs = SalesInfoTable.objects.filter(lead_table=lead)
                        if sales_qs.exists():
                            if not sales_qs.filter(status__iexact='closed').exists():
                                block = True
                                break
                        else:
                            block = True
                            break

                    if block:
                        failed_entries.append({
                            'calling_number': calling_number,
                            'reason': 'Lead already exists and is not closed'
                        })
                        continue

                    # Create Lead
                    LeadTable.objects.create(
                        customer_name=customer_name,
                        customer_type=customer_type,
                        calling_number=calling_number,
                        enquiry_type=enquiry_type,
                        enquiry_source=enquiry_source,
                        lead_date=lead_date,
                        lead_upload_type="Bulk",
                        created_by=user
                    )
                    success_count += 1

                except Exception as e:
                    failed_entries.append({
                        'calling_number': row.get('calling_number'),
                        'reason': str(e)
                    })

            return JsonResponse({
                'status': 'completed',
                'success_count': success_count,
                'failed_entries': failed_entries
            })

        except Exception as e:
            return JsonResponse({'status': 'error', 'message': str(e)}, status=500)

    return JsonResponse({'status': 'fail', 'message': 'Invalid request'}, status=400)

def download_excel_template(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Leads Template"

    # Add headers
    headers = ['lead_id', 'customer_name','Campaign_type', 'calling_number', 'enquiry_type', 'enquiry_source', 'lead_date']
    ws.append(headers)

    ws.append(['15', 'Sachin kr','Self', '9876543210', 'Product Inquiry', 'Website', '2025-07-14'])

    excel_file = BytesIO()
    wb.save(excel_file)
    excel_file.seek(0)

    response = HttpResponse(
        excel_file.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = 'attachment; filename="lead_template.xlsx"'
    return response


@login_required
def call_back_lead(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    # Base leads for current user
    leads = LeadTable.objects.filter(created_by=request.user).order_by('-created_at')

    # Get filters
    query = request.GET.get('query')
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')
    calling_status = request.GET.get('calling_status')
    sub_calling_status = request.GET.get('sub_calling_status')

    # Apply filters
    if calling_status:
        leads = leads.filter(calling_status__iexact=calling_status)

    if sub_calling_status:
        leads = leads.filter(sub_calling_status__iexact=sub_calling_status)
    else:
        leads = leads.filter(sub_calling_status__iexact='Call Back')  # default

    if start_date:
        leads = leads.filter(lead_date__gte=parse_date(start_date))

    if end_date:
        leads = leads.filter(lead_date__lte=parse_date(end_date))

    if query:
        leads = leads.filter(
            Q(customer_name__icontains=query) |
            Q(calling_number__icontains=query) |
            Q(enquiry_type__icontains=query) |
            Q(enquiry_source__icontains=query) |
            Q(sub_calling_status__icontains=query)
        )

    # Pagination
    paginator = Paginator(leads, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # Zones list (optional)
    zones = ZoneTable.objects.values_list('zone', flat=True).distinct()

    return render(request, 'crmapp/call_back_lead.html', {
        'menu_html': menu_html,
        'leads': page_obj,
        'zones': zones,
        'paginator': paginator,
        'page_obj': page_obj,
    })



@login_required
def follow_up_data(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    followup_with_time = TBLFollowUp.objects.filter(
        lead_table=OuterRef('pk'),
        followup_time__isnull=False
    )

    leads = LeadTable.objects.filter(
        created_by=request.user
    ).annotate(
        has_followup_time=Exists(followup_with_time)
    ).filter(
        has_followup_time=True
    ).order_by('-created_at')

    # Filters
    query = request.GET.get('query')
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')
    calling_status = request.GET.get('calling_status')
    sub_calling_status = request.GET.get('sub_calling_status')

    if calling_status:
        leads = leads.filter(calling_status__iexact=calling_status)

    if sub_calling_status:
        leads = leads.filter(sub_calling_status__iexact=sub_calling_status)

    if start_date:
        leads = leads.filter(lead_date__gte=parse_date(start_date))

    if end_date:
        leads = leads.filter(lead_date__lte=parse_date(end_date))

    if query:
        leads = leads.filter(
            Q(customer_name__icontains=query) |
            Q(calling_number__icontains=query) |
            Q(enquiry_type__icontains=query) |
            Q(enquiry_source__icontains=query) |
            Q(sub_calling_status__icontains=query)
        )

    # Pagination
    paginator = Paginator(leads, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    zones = ZoneTable.objects.values_list('zone', flat=True).distinct()

    return render(request, 'crmapp/follow_up_data.html', {
        'menu_html': menu_html,
        'leads': page_obj,
        'zones': zones,
        'paginator': paginator,
        'page_obj': page_obj,
    })


# @login_required
# def get_leads_by_user(request, user_id):
#     leads = LeadTable.objects.filter(created_by_id=user_id).values('id', 'customer_name','enquiry_source')
#     return JsonResponse(list(leads), safe=False)

@login_required
def get_leads_by_user(request, user_id):
    leads = LeadTable.objects.filter(created_by_id=user_id)

    source = request.GET.get("source")
    mobile = request.GET.get("mobile")
    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")

    # Filter: enquiry source
    if source:
        leads = leads.filter(enquiry_source__icontains=source.strip())

    # Filter: mobile
    if mobile:
        leads = leads.filter(calling_number__icontains=mobile.strip())

    # Filter: date range
    if start_date and end_date:
        leads = leads.filter(lead_date__range=[start_date, end_date])
    elif start_date:
        leads = leads.filter(lead_date__gte=start_date)
    elif end_date:
        leads = leads.filter(lead_date__lte=end_date)

    # Select only required fields
    leads = leads.values("id", "customer_name", "enquiry_source")

    return JsonResponse(list(leads), safe=False)



from django.template.loader import render_to_string
def send_lead_email(request, lead_id):
    try:
        # Fetch the lead
        lead = LeadTable.objects.get(id=lead_id)

        # Use the existing secure_url from the DB
        if not lead.secure_url:
            return HttpResponse("Secure URL not available for this lead.", status=400)

        secure_url = request.build_absolute_uri(lead.secure_url)

        # Prepare context for the email template
        context = {
            "lead": lead,
            "secure_url": secure_url,
            "formatted_date": lead.callback_time.strftime("%d %B %Y, %I:%M %p") if lead.callback_time else "",
        }

        # Render email content
        html_content = render_to_string("crmapp/lead_detail_email.html", context)
        text_content = "Lead Details - Please open in an HTML-supported email viewer."

        # Email details
        subject = "Validated Lead Information"
        from_email = settings.EMAIL_HOST_USER
        to = [lead.seller_email_id]

        # Ensure cc is a list or empty list
        cc = [lead.seller_email_id_L2] if lead.seller_email_id_L2 else []

        # Create and send the email
        msg = EmailMultiAlternatives(subject, text_content, from_email, to, cc=cc)
        msg.attach_alternative(html_content, "text/html")
        msg.send()

        return HttpResponse("Lead email sent successfully.")

    except LeadTable.DoesNotExist:
        return HttpResponse("Lead not found.", status=404)



@login_required
def not_connected_lead(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    # Base leads for current user
    leads = LeadTable.objects.filter(created_by=request.user).order_by('-created_at')

    # Get filters
    query = request.GET.get('query')
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')
    calling_status = request.GET.get('calling_status')
    sub_calling_status = request.GET.get('sub_calling_status')

    # Apply filters
    if calling_status:
        leads = leads.filter(calling_status__iexact=calling_status)
    else:
        leads = leads.filter(calling_status__iexact='Not Connect')

    if sub_calling_status:
        leads = leads.filter(sub_calling_status__iexact=sub_calling_status)

    if start_date:
        leads = leads.filter(lead_date__gte=parse_date(start_date))

    if end_date:
        leads = leads.filter(lead_date__lte=parse_date(end_date))

    if query:
        leads = leads.filter(
            Q(customer_name__icontains=query) |
            Q(calling_number__icontains=query) |
            Q(enquiry_type__icontains=query) |
            Q(enquiry_source__icontains=query) |
            Q(sub_calling_status__icontains=query)
        )

    # Pagination
    paginator = Paginator(leads, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # Zones list (optional)
    zones = ZoneTable.objects.values_list('zone', flat=True).distinct()

    return render(request, 'crmapp/not_connect_lead.html', {
        'menu_html': menu_html,
        'leads': page_obj,
        'zones': zones,
        'paginator': paginator,
        'page_obj': page_obj,
    })


@login_required
def new_lead(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    # Base leads for current user
    leads = LeadTable.objects.filter(created_by=request.user).order_by('-created_at')

    # Get filters
    query = request.GET.get('query')
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')
    calling_status = request.GET.get('calling_status')
    sub_calling_status = request.GET.get('sub_calling_status')

    # Apply filters
    if calling_status:
        leads = leads.filter(calling_status__iexact=calling_status)

    if sub_calling_status:
        leads = leads.filter(sub_calling_status__iexact=sub_calling_status)

    if start_date:
        leads = leads.filter(lead_date__gte=parse_date(start_date))

    if end_date:
        leads = leads.filter(lead_date__lte=parse_date(end_date))

    if query:
        leads = leads.filter(
            Q(customer_name__icontains=query) |
            Q(calling_number__icontains=query) |
            Q(enquiry_type__icontains=query) |
            Q(enquiry_source__icontains=query) |
            Q(sub_calling_status__icontains=query)
        )
    leads = leads.filter(Q(secure_url__isnull=True) | Q(secure_url__exact='')).order_by('-created_at')

    # Pagination
    paginator = Paginator(leads, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    # Zones list (optional)
    zones = ZoneTable.objects.values_list('zone', flat=True).distinct()

    return render(request, 'crmapp/new_lead.html', {
        'menu_html': menu_html,
        'leads': page_obj,
        'zones': zones,
        'paginator': paginator,
        'page_obj': page_obj,
    })


####### Agent Lead page code start ######################
from django.utils.timezone import now
from datetime import datetime, time

@login_required
def agent_lead(request):
    # ---------------- MENU ---------------- #
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        menu_tree.setdefault(item.parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    # ---------------- BASE QUERY ---------------- #
    leads = LeadTable.objects.filter(created_by=request.user)

    # ---------------- FILTER PARAMS ---------------- #
    query = request.GET.get('query')
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')
    lead_closer_status = request.GET.get('lead_closer_status')
    lead_closer_status_new = request.GET.get('lead_closer_status_new')

    # ---------------- DATE LOGIC ---------------- #
    today = now().date()

    if start_date and end_date:
        start_dt = datetime.combine(
            datetime.strptime(start_date, "%Y-%m-%d").date(),
            time.min
        )
        end_dt = datetime.combine(
            datetime.strptime(end_date, "%Y-%m-%d").date(),
            time.max
        )

        leads = leads.filter(
            created_at__range=(start_dt, end_dt)
        )
    else:
        leads = leads.filter(
            created_at__date=today
        )

    # ---------------- STATUS FILTERS ---------------- #
    if lead_closer_status:
        leads = leads.filter(lead_closer_status__iexact=lead_closer_status)

    if lead_closer_status_new:
        leads = leads.filter(lead_closer_status_new__iexact=lead_closer_status_new)

    # ---------------- SEARCH ---------------- #
    if query:
        leads = leads.filter(
            Q(customer_name__icontains=query) |
            Q(calling_number__icontains=query) |
            Q(enquiry_type__icontains=query) |
            Q(enquiry_source__icontains=query) |
            Q(sub_calling_status__icontains=query)
        )

    # ---------------- ORDERING ---------------- #
    leads = leads.order_by('-created_at')

    # ================= LEAD BUCKETS ================= #

    # New Leads (Pending / Null)
    new_leads = leads.filter(
        Q(lead_closer_status__isnull=True) |
        Q(lead_closer_status__iexact='pending')
    )

    # Follow-ups (Lead Closer Final)
    followups = leads.filter(
        lead_closer_status_new__iexact='followup'
    )

    # RNR (Ring No Response)
    # rnr_leads = leads.filter(
    #     lead_closer_status__iexact='no_response'
    # )
    rnr_leads = leads.filter(
        lead_closer_status__in=[
            'no_response',
            'attempted_1',
            'attempted_2',
            'attempted_3',
            'attempted_4'
        ]
    )

    # ---------------- COUNTS ---------------- #
    total_leads = leads.count()
    new_leads_count = new_leads.count()
    followups_count = followups.count()
    rnr_count = rnr_leads.count()

    # ---------------- PAGINATION ---------------- #
    paginator = Paginator(leads, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    querydict = request.GET.copy()
    querydict.pop('page', None)
    querystring = querydict.urlencode()

    # ---------------- ZONES ---------------- #
    zones = ZoneTable.objects.values_list('zone', flat=True).distinct()

    # ---------------- RENDER ---------------- #
    return render(request, 'crmapp/agent_lead.html', {
        'menu_html': menu_html,
        'leads': page_obj,
        'zones': zones,
        'page_obj': page_obj,

        # Counts
        'total_leads': total_leads,
        'new_leads_count': new_leads_count,
        'followups_count': followups_count,
        'rnr_count': rnr_count,
        'querystring': querystring,

    })


####### Agent Lead page code End ########################





########## whatsapp view api  ##########

@csrf_exempt
def send_whatsapp_message(request):
    if request.method == "POST":
        try:
            data = json.loads(request.body)

            phone = data.get("phone")
            template_id = data.get("templateId", "purchase_query")


            payload = {
                "message": {
                    "channel": "WABA",
                    "content": {
                        "preview_url": False,
                        "type": "TEMPLATE",
                        "template": {
                            "templateId": template_id,
                            "parameterValues": {}  # Use if template needs dynamic values
                        },
                        "shorten_url": True
                    },
                    "recipient": {
                        "to": phone,
                        "recipient_type": "individual",
                        "reference": {
                            "cust_ref": "Some Customer Ref",
                            "messageTag1": "Message Tag Val1",
                            "conversationId": "Some Optional Conversation ID"
                        }
                    },
                    "sender": {
                        "from": "918977754652"
                    },
                    "preferences": {
                        "webHookDNId": "1001"
                    }
                },
                "metaData": {
                    "version": "v1.0.9"
                }
            }

            headers = {
                "Authentication": "Bearer KqHuXlEn8rg1wOv5slUhuA==",
                "Content-Type": "application/json"
            }

            response = requests.post(
                "https://rcmapi.instaalerts.zone/services/rcm/sendMessage",
                headers=headers,
                json=payload
            )

            return JsonResponse(response.json(), status=response.status_code)

        except Exception as e:
            return JsonResponse({"error": str(e)}, status=500)



@login_required
def call_date(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    from_date_str = request.GET.get('from_date')
    to_date_str = request.GET.get('to_date')

    if from_date_str and to_date_str:
        from_date = parse_date(from_date_str)
        to_date = parse_date(to_date_str)

        if not from_date or not to_date:
            return render(request, 'crmapp/leads_export.html', {
                "menu_html": menu_html,
                "error": "Invalid date format."
            })

        # from_datetime = datetime.combine(from_date, datetime.min.time())
        # to_datetime = datetime.combine(to_date, datetime.max.time())

        # leads = LeadTable.objects.filter(created_at__range=(from_datetime, to_datetime))
        leads = LeadTable.objects.filter(call_date__range=(from_date, to_date))

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Leads"

        ws.append([
            'ID',
            'Unique Id',
            'Customer Name', 'Customer Type', 'Calling Number', 'Enquiry Type', 'Enquiry Source', 'Sub Enquiry Source',
            'Lead Date', 'Call Date', 'Call Type', 'Calling Status', 'Interested Status',
            'Sub Calling Status', 'Sub Sub Calling Status', 'Select Business', 'Buyer Type',
            'Lead Status', 'Construction Level', 'Name', 'Alternative Number', 'Email ID',
            'Address', 'Landmark', 'Brand', 'Product', 'Sub Product',
            'State', 'District', 'Zone', 'Pincode', 'Agent Name',
            'Order Qty', 'Order Description', 'Order Value', 'Customer Type Select',
            'Registration Status', 'Remark', 'Secure URL', 'Seller Email ID', 'Seller Phone No','Lead Closer Status',
            'Lead Closer Status New',
            'Lead Close Date',
            'Final Lead Close Date',
            'Created By', 'Updated By', 'Created At', 'Updated At',

            # --- Sales Info ---
            'Sale MT', 'Sale INR', 'Sale Team Remarks',
            'Sale Lead Status', 'CC Final Remarks',
            'Sale Lead Category', 'Sale Product',
            'Sale Product Value', 'Sale Status'
        ])

        for idx, lead in enumerate(leads, start=1):
            sales = SalesInfoTable.objects.filter(lead_table=lead).first()
            ws.append([
                idx,
                f"BN{lead.pk}",
                lead.customer_name,
                lead.customer_type,
                lead.calling_number,
                lead.enquiry_type,
                lead.enquiry_source,
                lead.sub_enquiry_source,
                lead.lead_date.strftime('%Y-%m-%d') if lead.lead_date else '',
                lead.call_date.strftime('%Y-%m-%d') if lead.call_date else '',
                lead.call_type,
                lead.calling_status,
                lead.interested_status,
                lead.sub_calling_status,
                lead.sub_sub_calling_status,
                lead.select_bus,
                lead.buyer_type,
                lead.lead_status,
                lead.construction_level,
                lead.name,
                lead.alternative_number,
                lead.email_id,
                lead.address,
                lead.landmark,
                lead.brand,
                lead.product,
                lead.sub_product,
                lead.state,
                lead.district,
                lead.zone,
                lead.pin_code,
                str(lead.created_by).split('@')[0] if lead.created_by else '',
                lead.order_qty,
                lead.order_description,
                float(lead.order_value) if lead.order_value else '',
                lead.customer_type_select,
                lead.registration_status,
                lead.remark,
                lead.secure_url,
                lead.seller_email_id,
                lead.seller_phone_no,
                lead.lead_closer_status,
                lead.lead_closer_status_new,
                lead.lead_close_date,
                lead.final_lead_close_date,
                str(lead.created_by) if lead.created_by else '',
                str(lead.updated_by) if lead.updated_by else '',
                lead.created_at.strftime('%Y-%m-%d %H:%M:%S') if lead.created_at else '',
                lead.updated_at.strftime('%Y-%m-%d %H:%M:%S') if lead.updated_at else '',

                sales.sale_mt if sales else '',
                sales.sale_inr if sales else '',
                sales.sale_team_remarks if sales else '',
                sales.lead_status if sales else '',
                sales.cc_final_remarks_reformat if sales else '',
                sales.lead_category if sales else '',
                sales.product if sales else '',
                sales.product_value if sales else '',
                sales.status if sales else '',
            ])

        file_stream = BytesIO()
        wb.save(file_stream)
        file_stream.seek(0)

        return FileResponse(
            file_stream,
            as_attachment=True,
            filename='call_data.xlsx',
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    # No export, show template
    return render(request, 'crmapp/call_date.html', {
        "menu_html": menu_html
    })


@csrf_exempt
def upload_leads_update(request):
    if request.method == 'POST' and request.FILES.get('file'):
        excel_file = request.FILES['file']

        try:
            df = pd.read_excel(excel_file)
            success_count = 0
            update_count = 0
            failed_entries = []

            for _, row in df.iterrows():
                try:
                    unique_id = str(row.get('Unique Id', '')).strip()
                    calling_number = str(row.get('Calling Number', '')).strip()
                    customer_name = str(row.get('Customer Name', '')).strip()

                    if not calling_number:
                        failed_entries.append({
                            'Customer Name': customer_name or 'Unknown',
                            'reason': 'Calling Number is missing'
                        })
                        continue

                    # Try to find existing lead by Unique ID
                    lead = None
                    if unique_id:
                        try:
                            numeric_id = int(''.join(filter(str.isdigit, unique_id)))
                            lead = LeadTable.objects.filter(id=numeric_id).first()
                        except ValueError:
                            lead = None

                    # --- Update existing lead ---
                    if lead:
                        # Update all fields if present
                        lead.calling_number = calling_number
                        lead.customer_name = customer_name
                        lead.customer_type = row.get('Customer Type') or lead.customer_type
                        lead.enquiry_type = row.get('Enquiry Type') or lead.enquiry_type
                        lead.enquiry_source = row.get('Enquiry Source') or lead.enquiry_source
                        lead.sub_enquiry_source = row.get('Sub Enquiry Source') or lead.sub_enquiry_source
                        lead.lead_date = pd.to_datetime(row.get('Lead Date')).date() if not pd.isna(row.get('Lead Date')) else lead.lead_date
                        lead.call_date = pd.to_datetime(row.get('Call Date')).date() if not pd.isna(row.get('Call Date')) else lead.call_date
                        lead.call_type = row.get('Call Type') or lead.call_type
                        lead.calling_status = row.get('Calling Status') or lead.calling_status
                        lead.interested_status = row.get('Interested Status') or lead.interested_status
                        lead.sub_calling_status = row.get('Sub Calling Status') or lead.sub_calling_status
                        lead.sub_sub_calling_status = row.get('Sub Sub Calling Status') or lead.sub_sub_calling_status
                        lead.select_bus = row.get('Select Business') or lead.select_bus
                        lead.buyer_type = row.get('Buyer Type') or lead.buyer_type
                        lead.lead_status = row.get('Lead Status') or lead.lead_status
                        lead.construction_level = row.get('Construction Level') or lead.construction_level
                        lead.name = row.get('Name') or lead.name
                        lead.alternative_number = row.get('Alternative Number') or lead.alternative_number
                        lead.email_id = row.get('Email ID') or lead.email_id
                        lead.address = row.get('Address') or lead.address
                        lead.landmark = row.get('Landmark') or lead.landmark
                        lead.brand = row.get('Brand') or lead.brand
                        lead.product = row.get('Product') or lead.product
                        lead.sub_product = row.get('Sub Product') or lead.sub_product
                        lead.state = row.get('State') or lead.state
                        lead.district = row.get('District') or lead.district
                        lead.zone = row.get('Zone') or lead.zone
                        lead.pin_code = row.get('Pincode') or lead.pin_code
                        lead.agent_name = row.get('Agent Name') or lead.agent_name
                        lead.order_qty = int(row.get('Order Qty')) if not pd.isna(row.get('Order Qty')) else lead.order_qty
                        lead.order_description = row.get('Order Description') or lead.order_description
                        lead.order_value = float(row.get('Order Value')) if not pd.isna(row.get('Order Value')) else lead.order_value
                        lead.customer_type_select = row.get('Customer Type Select') or lead.customer_type_select
                        lead.registration_status = row.get('Registration Status') or lead.registration_status
                        lead.remark = row.get('Remark') or lead.remark
                        lead.secure_url = row.get('Secure URL') or lead.secure_url
                        lead.seller_email_id = row.get('Seller Email ID') or lead.seller_email_id
                        lead.seller_phone_no = row.get('Seller Phone No') or lead.seller_phone_no
                        lead.seller_email_id_L2 = row.get('Seller Email ID L2') or lead.seller_email_id_L2
                        lead.seller_phone_no_L2 = row.get('Seller Phone No L2') or lead.seller_phone_no_L2
                        lead.lead_closer_status = row.get('Lead Closer Status') or lead.lead_closer_status
                        lead.lead_closer_status_new = row.get('Lead Closer Status New') or lead.lead_closer_status_new
                        lead.lead_close_date = pd.to_datetime(row.get('Lead Close Date')).date() if not pd.isna(row.get('Lead Close Date')) else lead.lead_close_date
                        lead.final_lead_close_date = pd.to_datetime(row.get('Final Lead Close Date')).date() if not pd.isna(row.get('Final Lead Close Date')) else lead.final_lead_close_date

                        if request.user.is_authenticated:
                            lead.updated_by = request.user

                        lead.save()
                        update_count += 1

                    # --- Create new lead if Unique Id missing or not found ---
                    else:
                        lead = LeadTable(
                            calling_number=calling_number,
                            customer_name=customer_name,
                            customer_type=row.get('Customer Type') or None,
                            enquiry_type=row.get('Enquiry Type') or None,
                            enquiry_source=row.get('Enquiry Source') or None,
                            sub_enquiry_source=row.get('Sub Enquiry Source') or None,
                            lead_date=pd.to_datetime(row.get('Lead Date')).date() if not pd.isna(row.get('Lead Date')) else None,
                            call_date=pd.to_datetime(row.get('Call Date')).date() if not pd.isna(row.get('Call Date')) else None,
                            call_type=row.get('Call Type') or None,
                            calling_status=row.get('Calling Status') or None,
                            interested_status=row.get('Interested Status') or None,
                            sub_calling_status=row.get('Sub Calling Status') or None,
                            sub_sub_calling_status=row.get('Sub Sub Calling Status') or None,
                            select_bus=row.get('Select Business') or None,
                            buyer_type=row.get('Buyer Type') or None,
                            lead_status=row.get('Lead Status') or None,
                            construction_level=row.get('Construction Level') or None,
                            name=row.get('Name') or None,
                            alternative_number=row.get('Alternative Number') or None,
                            email_id=row.get('Email ID') or None,
                            address=row.get('Address') or None,
                            landmark=row.get('Landmark') or None,
                            brand=row.get('Brand') or None,
                            product=row.get('Product') or None,
                            sub_product=row.get('Sub Product') or None,
                            state=row.get('State') or None,
                            district=row.get('District') or None,
                            zone=row.get('Zone') or None,
                            pin_code=row.get('Pincode') or None,
                            agent_name=row.get('Agent Name') or None,
                            order_qty=int(row.get('Order Qty')) if not pd.isna(row.get('Order Qty')) else None,
                            order_description=row.get('Order Description') or None,
                            order_value=float(row.get('Order Value')) if not pd.isna(row.get('Order Value')) else None,
                            customer_type_select=row.get('Customer Type Select') or None,
                            registration_status=row.get('Registration Status') or None,
                            remark=row.get('Remark') or None,
                            secure_url=row.get('Secure URL') or None,
                            seller_email_id=row.get('Seller Email ID') or None,
                            seller_phone_no=row.get('Seller Phone No') or None,
                            seller_email_id_L2=row.get('Seller Email ID L2') or None,
                            seller_phone_no_L2=row.get('Seller Phone No L2') or None,
                            lead_closer_status=row.get('Lead Closer Status') or None,
                            lead_closer_status_new=row.get('Lead Closer Status New') or None,
                            lead_close_date=pd.to_datetime(row.get('Lead Close Date')).date() if not pd.isna(row.get('Lead Close Date')) else None,
                            final_lead_close_date=pd.to_datetime(row.get('Final Lead Close Date')).date() if not pd.isna(row.get('Final Lead Close Date')) else None,
                            lead_upload_type="Bulk"
                        )

                        if request.user.is_authenticated:
                            lead.created_by = request.user
                            lead.updated_by = request.user

                        lead.save()
                        success_count += 1

                except Exception as e:
                    failed_entries.append({
                        'Customer Name': customer_name or 'Unknown',
                        'reason': str(e)
                    })

            return JsonResponse({
                'status': 'completed',
                'created': success_count,
                'updated': update_count,
                'failed': len(failed_entries),
                'failed_entries': failed_entries
            })

        except Exception as e:
            return JsonResponse({'status': 'error', 'message': str(e)}, status=500)

    return JsonResponse({'status': 'fail', 'message': 'Invalid request'}, status=400)



def download_excel_template_update(request):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Leads Update Template"

    headers = [
        'Unique Id','Customer Name', 'Customer Type', 'Calling Number', 'Enquiry Type', 'Enquiry Source',
        'Sub Enquiry Source', 'Lead Date', 'Call Date', 'Call Type', 'Calling Status', 'Interested Status',
        'Sub Calling Status', 'Sub Sub Calling Status', 'Select Business', 'Buyer Type', 'Lead Status',
        'Construction Level', 'Name', 'Alternative Number', 'Email ID', 'Address', 'Landmark', 'Brand',
        'Product', 'Sub Product', 'State', 'District', 'Zone', 'Pincode', 'Agent Name', 'Order Qty',
        'Order Description', 'Order Value', 'Customer Type Select', 'Registration Status', 'Remark',
        'Secure URL', 'Seller Email ID', 'Seller Phone No', 'Seller Email ID L2', 'Seller Phone No L2',
        'Lead Closer Status', 'Lead Closer Status New', 'Lead Close Date', 'Final Lead Close Date',
        'Created By', 'Updated By', 'Created At', 'Updated At'
    ]
    ws.append(headers)

    # Optional sample row
    sample_row = [
        'BN1','Sachin Kumar', 'Self', '9876543210', 'Product Inquiry', 'Website', 'Sub Source',
        '2025-07-14', '2025-07-14', 'Inbound', 'Connected', 'Interested', 'Follow-up', 'Final',
        'Bus A', 'Retail', 'Open', 'Level 1', 'Sachin', '9876543210', 'sachin@example.com',
        'Some Address', 'Near Park', 'BrandX', 'ProductY', 'SubProductZ', 'State1', 'District1',
        'Zone1', '123456', 'AgentX', 10, 'Sample Order', 1000.00, 'Type1', 'Registered', 'No remark',
        'http://secureurl.com', 'seller@example.com', '9876543210', 'seller2@example.com', '9876501234',
        'Closed', 'Closed New', '2025-07-20', '2025-07-21', 'admin', 'admin', '2025-07-14 10:00', '2025-07-14 10:30'
    ]
    ws.append(sample_row)

    excel_file = BytesIO()
    wb.save(excel_file)
    excel_file.seek(0)

    response = HttpResponse(
        excel_file.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = 'attachment; filename="lead_update_template.xlsx"'
    return response


from django.shortcuts import render

def privacy_policy(request):
    return render(request, "crmapp/privacy_policy.html")


def terms_of_service (request):
    return render(request,"crmapp/terms_of_service.html")

def data_deletion (request):
    return render(request,"crmapp/data_deletion.html")




@login_required
def fr_leads_export(request):
    menu_items = MenuItem.objects.filter(is_active=True).order_by('order')
    menu_tree = {}
    for item in menu_items:
        parent_id = item.parent_id
        menu_tree.setdefault(parent_id, []).append(item)
    menu_html = render_menu(None, menu_tree)

    from_date_str = request.GET.get('from_date')
    to_date_str = request.GET.get('to_date')

    if from_date_str and to_date_str:
        from_date = parse_date(from_date_str)
        to_date = parse_date(to_date_str)

        if not from_date or not to_date:
            return render(request, 'crmapp/leads_export.html', {
                "menu_html": menu_html,
                "error": "Invalid date format."
            })

        from_datetime = datetime.combine(from_date, datetime.min.time())
        to_datetime = datetime.combine(to_date, datetime.max.time())

        leads = LeadTable.objects.filter(created_at__range=(from_datetime, to_datetime))

        leads_list = list(leads)

        numbers = list(set([
            lead.calling_number for lead in leads_list if lead.calling_number
        ]))

        first_call_map = {}

        if numbers:
            format_strings = ','.join(['%s'] * len(numbers))

            sql = f"""
                SELECT phone_number, MIN(call_date) as first_call_date
                FROM vicidial_log
                WHERE phone_number IN ({format_strings})
                GROUP BY phone_number
            """

            from django.db import connections

            with connections['asterisk'].cursor() as cursor:
                cursor.execute(sql, numbers)
                rows = cursor.fetchall()

            first_call_map = {
                row[0]: row[1] for row in rows
            }

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Leads"

        ws.append([
            'ID',
            'Unique Id',
            'Customer Name', 'Customer Type', 'Calling Number', 'Enquiry Type', 'Enquiry Source', 'Sub Enquiry Source',
            'Lead Date', 'Call Date', 'Call Type', 'Calling Status', 'Interested Status',
            'Sub Calling Status', 'Sub Sub Calling Status', 'Select Business', 'Buyer Type',
            'Lead Status', 'Construction Level', 'Name', 'Alternative Number', 'Email ID',
            'Address', 'Landmark', 'Brand', 'Product', 'Sub Product',
            'State', 'District', 'Zone', 'Pincode', 'Agent Name',
            'Order Qty', 'Order Description', 'Order Value', 'Customer Type Select',
            'Registration Status', 'Remark', 'Secure URL', 'Sales Officer Email Id', 'Sales Officer Contact Number','Lead Closer Status',
            'Lead Closer Status New',
            'merged Lead Closer Status',
            'Lead Close Date',
            'Final Lead Close Date',
            'Lead Upload Type',
            'Created By', 'Updated By', 'Created At', 'Updated At',
            'First Response Time (Minutes)',

            # --- Sales Info ---
            'Sale MT', 'Sale INR', 'Sale Team Remarks',
            'Sale Lead Status', 'CC Final Remarks',
            'Sale Lead Category', 'Sale Product',
            'Sale Product Value', 'Sale Status'
        ])

        from django.utils import timezone

        for idx, lead in enumerate(leads_list, start=1):
            sales = SalesInfoTable.objects.filter(lead_table=lead).first()

            first_call = first_call_map.get(lead.calling_number)

            frt_minutes = ''

            if first_call and lead.created_at:

                # Fix timezone issue (IMPORTANT)
                if timezone.is_naive(first_call):
                    first_call = timezone.make_aware(
                        first_call, timezone.get_current_timezone()
                    )

                frt_seconds = (first_call - lead.created_at).total_seconds()
                frt_minutes = round(frt_seconds / 60, 2)

            if lead.lead_closer_status and lead.lead_closer_status_new:
                merged_status = f"{lead.lead_closer_status} | {lead.lead_closer_status_new}"
            else:
                merged_status = lead.lead_closer_status or lead.lead_closer_status_new

            ws.append([
                idx,
                f"BN{lead.pk}",
                lead.customer_name,
                lead.customer_type,
                lead.calling_number,
                lead.enquiry_type,
                lead.enquiry_source,
                lead.sub_enquiry_source,
                lead.lead_date.strftime('%Y-%m-%d') if lead.lead_date else '',
                lead.call_date.strftime('%Y-%m-%d') if lead.call_date else '',
                lead.call_type,
                lead.calling_status,
                lead.interested_status,
                lead.sub_calling_status,
                lead.sub_sub_calling_status,
                lead.select_bus,
                lead.buyer_type,
                lead.lead_status,
                lead.construction_level,
                lead.name,
                lead.alternative_number,
                lead.email_id,
                lead.address,
                lead.landmark,
                lead.brand,
                lead.product,
                lead.sub_product,
                lead.state,
                lead.district,
                lead.zone,
                lead.pin_code,
                str(lead.created_by).split('@')[0] if lead.created_by else '',
                lead.order_qty,
                lead.order_description,
                float(lead.order_value) if lead.order_value else '',
                lead.customer_type_select,
                lead.registration_status,
                lead.remark,
                lead.secure_url,
                lead.seller_email_id,
                lead.seller_phone_no,
                lead.lead_closer_status,
                lead.lead_closer_status_new,
                merged_status,
                lead.lead_close_date,
                lead.final_lead_close_date,
                lead.lead_upload_type,
                str(lead.created_by) if lead.created_by else '',
                str(lead.updated_by) if lead.updated_by else '',
                lead.created_at.strftime('%Y-%m-%d %H:%M:%S') if lead.created_at else '',
                lead.updated_at.strftime('%Y-%m-%d %H:%M:%S') if lead.updated_at else '',
                frt_minutes,

                sales.sale_mt if sales else '',
                sales.sale_inr if sales else '',
                sales.sale_team_remarks if sales else '',
                sales.lead_status if sales else '',
                sales.cc_final_remarks_reformat if sales else '',
                sales.lead_category if sales else '',
                sales.product if sales else '',
                sales.product_value if sales else '',
                sales.sales_person_status if sales else '',
            ])

        file_stream = BytesIO()
        wb.save(file_stream)
        file_stream.seek(0)

        return FileResponse(
            file_stream,
            as_attachment=True,
            filename='fr_leads_data.xlsx',
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )

    # No export, show template
    return render(request, 'crmapp/leads_export.html', {
        "menu_html": menu_html
    })

######################################## Lead Data Api #####################################

import hmac
from functools import wraps

from django.db.models import Prefetch
from django.http import JsonResponse
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET

from .models import LeadTable, SalesInfoTable

LEADS_API_KEY = "FOXn1VBL4i6FgtR178lz9vIwqY8JQYGcCpaC0eHWklI"


def api_key_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        expected_key = LEADS_API_KEY
        if expected_key == "PASTE_YOUR_GENERATED_KEY_HERE":
            expected_key = None
        if not expected_key:
            return JsonResponse({
                "success": False,
                "message": "API authentication is not configured on the server."
            }, status=500)

        provided_key = request.headers.get("X-API-KEY")
        if not provided_key:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                provided_key = auth_header[len("Bearer "):].strip()

        if not provided_key or not hmac.compare_digest(
            provided_key.encode(), expected_key.encode()
        ):
            return JsonResponse({
                "success": False,
                "message": "Unauthorized. A valid API key is required."
            }, status=401)

        return view_func(request, *args, **kwargs)
    return _wrapped


@require_GET
@api_key_required
def leads_api(request):
    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")

    # Validate required dates
    if not start_date or not end_date:
        return JsonResponse({
            "success": False,
            "message": "start_date and end_date are required. Format: YYYY-MM-DD"
        }, status=400)

    start = parse_date(start_date)
    end = parse_date(end_date)

    if not start or not end:
        return JsonResponse({
            "success": False,
            "message": "Invalid date format. Use YYYY-MM-DD."
        }, status=400)

    if start > end:
        return JsonResponse({
            "success": False,
            "message": "start_date cannot be after end_date."
        }, status=400)

    # Filter by lead registration date (inclusive) - all records, no page limit.
    # Sales rows are prefetched in one query instead of one query per lead.
    leads = LeadTable.objects.filter(
        lead_date__range=(start, end)
    ).order_by("id").prefetch_related(
        Prefetch(
            "lead_table",
            queryset=SalesInfoTable.objects.order_by("-id"),
        )
    )

    results = []

    for lead in leads:
        # Latest related sales details, if available
        sales = list(lead.lead_table.all())
        sale = sales[0] if sales else None

        results.append({
            "Unique Id": lead.dialer_lead_id or str(lead.id),
            "Customer Name": lead.customer_name,
            "Customer Type": lead.customer_type,
            "Calling Number": lead.calling_number,
            "Enquiry Type": lead.enquiry_type,
            "Enquiry Source": lead.enquiry_source,
            "Sub Enquiry Source": lead.sub_enquiry_source,
            "Lead Register Date": (
                lead.lead_date.isoformat() if lead.lead_date else None
            ),
            "Lead Outcalled Date": (
                lead.call_date.isoformat() if lead.call_date else None
            ),
            "Call Type": lead.call_type,
            "Calling Status": lead.calling_status,
            "Interested Status": lead.interested_status,
            "Sub Calling Status": lead.sub_calling_status,
            "Sub Sub Calling Status": lead.sub_sub_calling_status,
            "Select Business": lead.select_bus,
            "Buyer Type": lead.buyer_type,
            "Lead Status": lead.lead_status,
            "Construction Level": lead.construction_level,
            "Alternative Number": lead.alternative_number,
            "Email ID": lead.email_id,
            "Address": lead.address,
            "Landmark": lead.landmark,
            "Brand": lead.brand,
            "Product": lead.product,
            "Sub Product": lead.sub_product,
            "State": lead.state,
            "District": lead.district,
            "Zone": lead.zone,
            "Pincode": lead.pin_code,
            "Agent Name": lead.agent_name,
            "Order Qty": lead.order_qty,
            "Order Description": lead.order_description,
            "Order Value": (
                str(lead.order_value)
                if lead.order_value is not None else None
            ),
            "Customer Type Select": lead.customer_type_select,
            "Registration Status": lead.registration_status,
            "Remark": lead.remark,
            "Secure URL": lead.secure_url,
            "Seller Email ID": lead.seller_email_id,
            "Seller Phone No": lead.seller_phone_no,
            "Seller Email ID L2": lead.seller_email_id_L2,
            "Seller Phone No L2": lead.seller_phone_no_L2,
            "Lead Closer Status": lead.lead_closer_status,
            "Lead Closer Status New": lead.lead_closer_status_new,
            "Lead Close Date": (
                lead.lead_close_date.isoformat()
                if lead.lead_close_date else None
            ),
            "Final Lead Close Date": (
                lead.final_lead_close_date.isoformat()
                if lead.final_lead_close_date else None
            ),
            "Lead Upload Type": lead.lead_upload_type,
            "Created By": lead.created_by_id,
            "Updated By": lead.updated_by_id,
            "Created At": (
                lead.created_at.isoformat() if lead.created_at else None
            ),
            "Updated At": (
                lead.updated_at.isoformat() if lead.updated_at else None
            ),

            # SalesInfoTable fields
            "Sale MT": sale.sale_mt if sale else None,
            "Sale INR": sale.sale_inr if sale else None,
            "Sale Team Remarks": sale.sale_team_remarks if sale else None,
            "Sale Lead Status": sale.lead_status if sale else None,
            "CC Final Remarks Reformat": (
                sale.cc_final_remarks_reformat if sale else None
            ),
            "Sale Lead Category": sale.lead_category if sale else None,
            "Sale Product": sale.product if sale else None,
            "Sale Product Value": sale.product_value if sale else None,
            "Sale Status": sale.status if sale else None,
        })

    return JsonResponse({
        "success": True,
        "count": len(results),
        "total_records": len(results),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "data": results,
    }, status=200)

########################################### netcore Api  ###########################
import hmac
import logging
import re
from datetime import date
from decimal import Decimal

import requests
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import LeadTable

logger = logging.getLogger(__name__)

NETCORE_URL = "https://netcoreapi-main-prod-us.netcorein.com/v5/contact/create"

# All of these come from settings.py (which should read them from environment variables)
NETCORE_API_KEY = "4501b15d16f657e08eacbc412e143dc0"
DEFAULT_BATCH_SIZE =  10
MAX_BATCH_SIZE = 100  # check Netcore's documented limit
PUSH_API_TOKEN = "GgbVh4Vu-NdGPQj-FPN5Dtsy7cwn1f7cKYlDgXW61NA"


# ---------------------------------------------------------------- auth

def is_authorized(request):
    """
    Caller must send:  Authorization: Bearer <LEAD_PUSH_API_TOKEN>
    Fails closed: if no token is configured, every request is rejected.
    """
    if not PUSH_API_TOKEN:
        return False

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return False

    supplied = auth_header[len("Bearer "):].strip()
    # Constant-time comparison so the token can't be guessed by timing responses
    return hmac.compare_digest(supplied.encode(), PUSH_API_TOKEN.encode())


# ---------------------------------------------------------------- batch size

def get_batch_size(request):
    """
    Read batch_size from the query string or POST form data, e.g. ?batch_size=50.
    Falls back to the default and is clamped to 1..MAX_BATCH_SIZE.
    """
    raw = request.GET.get("batch_size") or request.POST.get("batch_size")
    if not raw:
        return DEFAULT_BATCH_SIZE

    try:
        size = int(raw)
    except (TypeError, ValueError):
        raise ValueError("batch_size must be a whole number")

    if size < 1 or size > MAX_BATCH_SIZE:
        raise ValueError(f"batch_size must be between 1 and {MAX_BATCH_SIZE}")

    return size


# ---------------------------------------------------------------- helpers

def netcore_value(value):
    if value is None:
        return ""

    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")

    return str(value)


def netcore_int(value):
    if value is None or value == "":
        return ""

    try:
        return str(int(Decimal(str(value))))
    except (ValueError, TypeError, ArithmeticError):
        return ""


def build_contact(lead):
    # Indian numbers only: +91 98765 43210, 09876543210 and 9876543210 all match
    digits = re.sub(r"\D", "", lead.calling_number or "")
    if len(digits) < 10:
        return None
    phone = "91" + digits[-10:]

    attributes = {
        "CUSTOMER_NAME": netcore_value(lead.customer_name),
        "CAMPAIGN_TYPE": netcore_value(lead.customer_type),
        "CALLING_NUMBER": netcore_value(lead.calling_number),
        "ENQUIRY_TYPE": netcore_value(lead.enquiry_type),
        "ENQUIRY_SOURCES": netcore_value(lead.enquiry_source),
        "SUB_ENQUIRY_SOURCE": netcore_value(lead.sub_enquiry_source),
        "CALLING_STATUS": netcore_value(lead.calling_status),
        "SUB_CALLING_STATUS": netcore_value(lead.sub_calling_status),
        "SUB_SUB_CALLING_STATUS": netcore_value(lead.sub_sub_calling_status),
        "REMARK": netcore_value(lead.remark),
        "BUYER_TYPE": netcore_value(lead.buyer_type),
        "SELECT_BUS": netcore_value(lead.select_bus),
        "BRAND": netcore_value(lead.brand),
        "LEAD_STATUS": netcore_value(lead.lead_status),
        "CALL_TYPE": netcore_value(lead.call_type),
        "NAME": netcore_value(lead.name),
        "LEAD_DATE": netcore_value(lead.lead_date),
        "CALL_DATE": netcore_value(lead.call_date),
        "PINCODE": netcore_value(lead.pin_code),
        "DISTRICT": netcore_value(lead.district),
        "STATE": netcore_value(lead.state),
        "ZONE": netcore_value(lead.zone),
        "ORDER_QTY": netcore_int(lead.order_qty),
        "ORDER_VALUE": netcore_int(lead.order_value),
        "ORDER_DESCRIPTION": netcore_value(lead.order_description),
        "CONSTRUCTION_TYPE": netcore_value(lead.construction_level),
        "ALTERNATIVE_NUMBER": netcore_value(lead.alternative_number),
        "SALES_TEAM_EMAIL_ID_L1": netcore_value(lead.seller_email_id),
        "SALES_TEAM_PHONE_NO_L1": netcore_value(lead.seller_phone_no),
        "SALES_TEAM_EMAIL_ID_L2": netcore_value(lead.seller_email_id_L2),
        "SALES_TEAM_PHONE_NO_L2": netcore_value(lead.seller_phone_no_L2),
        "LEAD_CLOSER_FINAL": netcore_value(lead.final_lead_close_date),
        "LEAD_CLOSE_DATE": netcore_value(lead.lead_close_date),
        "ADDRESS": netcore_value(lead.address),
        "LANDMARK": netcore_value(lead.landmark),
    }

    contact = {
        "identity": phone,
        "mobile": phone,
        # Blank values are left out, so they never overwrite data in Netcore
        "attributes": {k: v for k, v in attributes.items() if v != ""},
    }

    email = (lead.email_id or "").strip()
    if email:
        try:
            validate_email(email)
            contact["email"] = email
        except ValidationError:
            pass

    return contact


# ---------------------------------------------------------------- view

@csrf_exempt  # fine here: this is a token-authenticated machine endpoint, not a browser form
@require_POST
def push_leads_to_netcore(request):
    if not is_authorized(request):
        return JsonResponse({"success": False, "message": "Unauthorized"}, status=401)

    if not NETCORE_API_KEY:
        logger.error("NETCORE_API_KEY is not configured")
        return JsonResponse({"success": False, "message": "Server not configured"}, status=500)

    try:
        batch_size = get_batch_size(request)
    except ValueError as exc:
        return JsonResponse({"success": False, "message": str(exc)}, status=400)

    today = timezone.localdate()

    leads = LeadTable.objects.filter(lead_date=today).order_by("id")
    paginator = Paginator(leads, batch_size)

    headers = {
        "accept": "application/json",
        "api-key": NETCORE_API_KEY,
        "content-type": "application/json",
    }

    sent_count = 0

    # Send every lead for today, one batch at a time
    for page_number in paginator.page_range:
        page = paginator.page(page_number)
        contacts = [build_contact(lead) for lead in page.object_list]
        contacts = [contact for contact in contacts if contact]

        if not contacts:
            continue

        payload = {
            "data": {
                "contact_type": "identified",
                "contacts": contacts,
            }
        }

        try:
            response = requests.post(NETCORE_URL, json=payload, headers=headers, timeout=30)
        except requests.RequestException:
            # Log details server-side; don't echo internal errors back to the caller
            logger.exception("Could not connect to Netcore (batch %s)", page_number)
            return JsonResponse({
                "success": False,
                "message": "Could not connect to Netcore",
                "date": str(today),
                "batch_size": batch_size,
                "total_leads": paginator.count,
                "sent_count": sent_count,
            }, status=502)

        if not response.ok:
            logger.error(
                "Netcore returned %s for batch %s: %s",
                response.status_code, page_number, response.text[:1000],
            )
            return JsonResponse({
                "success": False,
                "message": "Netcore API request failed",
                "netcore_status": response.status_code,
                "date": str(today),
                "batch_size": batch_size,
                "total_leads": paginator.count,
                "sent_count": sent_count,
            }, status=502)

        sent_count += len(contacts)

    return JsonResponse({
        "success": True,
        "message": "Leads sent to Netcore",
        "date": str(today),
        "batch_size": batch_size,
        "total_leads": paginator.count,
        "sent_count": sent_count,
    })

############################### Alpha Api ##############

@csrf_exempt
@require_POST
def alpha_call_webhook(request):
    try:
        data = json.loads(request.body)

        uid = data.get('uid')

        if not uid:
            return JsonResponse({
                "success": False,
                "message": "UID is required"
            }, status=400)

        call_data, created = AlphaCallWebhook.objects.update_or_create(
            uid=int(uid),
            defaults={
                'agent': data.get('agent'),
                'phone_number': data.get('phone_number'),
                'call_start_time': data.get('call_start_time'),
                'call_connect_time': data.get('call_connect_time'),
                'call_end_time': data.get('call_end_time'),
                'call_type': data.get('call_type'),
                'duration': str(data.get('duration', '')),
                'queue_id': data.get('queue_id'),
                'dialer_disposition': data.get('dialer_disposition'),
            }
        )

        return JsonResponse({
            "success": True,
            "message": "Call data saved successfully",
            "uid": call_data.uid,
            "created": created
        }, status=201 if created else 200)

    except (ValueError, TypeError):
        return JsonResponse({
            "success": False,
            "message": "UID must be an integer"
        }, status=400)

    except json.JSONDecodeError:
        return JsonResponse({
            "success": False,
            "message": "Invalid JSON"
        }, status=400)

    except Exception as e:
        return JsonResponse({
            "success": False,
            "message": str(e)
        }, status=500)


########################### CDR_REPORT API ############################################

import hmac
from datetime import datetime, time
from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.views.decorators.http import require_GET

from .models import CDRReport


CDR_API_KEY = "mtCKNyTwuoM_Bg6bj9hdfYEBWVvWvn2L4XqxzshdbM8"


def cdr_api_key_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        expected_key = CDR_API_KEY
        if not expected_key or expected_key == "PASTE_YOUR_GENERATED_KEY_HERE":
            return JsonResponse({
                "success": False,
                "message": "API authentication is not configured on the server."
            }, status=500)

        provided_key = request.headers.get("X-API-KEY")
        if not provided_key:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                provided_key = auth_header[len("Bearer "):].strip()

        if not provided_key or not hmac.compare_digest(
            provided_key.encode(), expected_key.encode()
        ):
            return JsonResponse({
                "success": False,
                "message": "Unauthorized. A valid API key is required."
            }, status=401)

        return view_func(request, *args, **kwargs)
    return _wrapped


def _parse_value(value, end_of_day=False):
    """
    Accepts 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM:SS'.
    Returns (datetime, has_time) or (None, False) if invalid.
    """
    value = value.strip().replace("T", " ")
    dt = parse_datetime(value)
    has_time = dt is not None
    if dt is None:
        d = parse_date(value)
        if d is None:
            return None, False
        dt = datetime.combine(d, time.max if end_of_day else time.min)
    if settings.USE_TZ and timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt, has_time


def _iso(value):
    return value.isoformat() if value else None


@require_GET
@cdr_api_key_required
def cdr_api(request):
    start_param = request.GET.get("start_date")
    end_param = request.GET.get("end_date")

    if not start_param or not end_param:
        return JsonResponse({
            "success": False,
            "message": "start_date and end_date are required. "
                       "Format: YYYY-MM-DD or YYYY-MM-DD HH:MM:SS"
        }, status=400)

    start, start_has_time = _parse_value(start_param)
    end, end_has_time = _parse_value(end_param, end_of_day=True)

    if not start or not end:
        return JsonResponse({
            "success": False,
            "message": "Invalid format. Use YYYY-MM-DD or YYYY-MM-DD HH:MM:SS."
        }, status=400)

    if start > end:
        return JsonResponse({
            "success": False,
            "message": "start_date cannot be after end_date."
        }, status=400)

    # Filter on call start_time (inclusive). Dates only -> full days.
    records = CDRReport.objects.filter(
        start_time__gte=start,
        start_time__lte=end,
    ).order_by("start_time", "id")

    # No limit: return every matching record
    results = []
    for r in records.iterator(chunk_size=2000):
        results.append({
            "Id": r.id,
            "Unique Id": r.uniqueid,
            "N Unique Id": r.nuniqueid,
            "Lead Id": r.lead_id,
            "Agent": r.agent,
            "Phone Number": r.phone_number,
            "Call Date": _iso(r.call_date),
            "Call Status": r.call_status,
            "Start Time": _iso(r.start_time),
            "End Time": _iso(r.end_time),
            "Length In Sec": r.length_in_sec,
            "Length In Min": r.length_in_min,
            "Campaign Id": r.campaign_id,
            "Term Reason": r.term_reason,
            "Report Date Start": _iso(r.report_date_start),
            "Report Date End": _iso(r.report_date_end),
            "Pulled At": _iso(r.pulled_at),
        })

    return JsonResponse({
        "success": True,
        "count": len(results),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "data": results,
    }, status=200)


######################### CallyzerCallLog Api ######################

import hmac
from functools import wraps

from django.http import JsonResponse
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET

from .models import CallyzerCallLog


CALLYZER_API_KEY = "1Rrx2QDL-qEwdtT6MVzGQOKDcgSrWX4fUh3Im02mcSw"


def callyzer_api_key_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        expected_key = CALLYZER_API_KEY
        if not expected_key or expected_key == "PASTE_YOUR_GENERATED_KEY_HERE":
            return JsonResponse({
                "success": False,
                "message": "API authentication is not configured on the server."
            }, status=500)

        provided_key = request.headers.get("X-API-KEY")
        if not provided_key:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                provided_key = auth_header[len("Bearer "):].strip()

        if not provided_key or not hmac.compare_digest(
            provided_key.encode(), expected_key.encode()
        ):
            return JsonResponse({
                "success": False,
                "message": "Unauthorized. A valid API key is required."
            }, status=401)

        return view_func(request, *args, **kwargs)
    return _wrapped


def _iso(value):
    return value.isoformat() if value else None


@require_GET
@callyzer_api_key_required
def callyzer_api(request):
    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")

    if not start_date or not end_date:
        return JsonResponse({
            "success": False,
            "message": "start_date and end_date are required. Format: YYYY-MM-DD"
        }, status=400)

    start = parse_date(start_date)
    end = parse_date(end_date)

    if not start or not end:
        return JsonResponse({
            "success": False,
            "message": "Invalid date format. Use YYYY-MM-DD."
        }, status=400)

    if start > end:
        return JsonResponse({
            "success": False,
            "message": "start_date cannot be after end_date."
        }, status=400)

    # Filter by call_date (inclusive) - no limit, all matching records
    calls = CallyzerCallLog.objects.filter(
        call_date__range=(start, end)
    ).order_by("call_date", "call_time", "id")

    results = []
    for c in calls.iterator(chunk_size=2000):
        results.append({
            "Id": c.id,
            "Call Id": c.call_id,
            "Emp Name": c.emp_name,
            "Emp Code": c.emp_code,
            "Emp Number": c.emp_number,
            "Client Name": c.client_name,
            "Client Number": c.client_number,
            "Duration": c.duration,
            "Call Type": c.call_type,
            "Call Date": _iso(c.call_date),
            "Call Time": _iso(c.call_time),
            "Note": c.note,
            "Call Recording URL": c.call_recording_url,
            "CRM Status": c.crm_status,
            "Reminder Date": _iso(c.reminder_date),
            "Reminder Time": _iso(c.reminder_time),
            "Synced At": _iso(c.synced_at),
            "Modified At": _iso(c.modified_at),
            "Created At": _iso(c.created_at),
        })

    return JsonResponse({
        "success": True,
        "count": len(results),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "data": results,
    }, status=200)


################  alpha_api #########################

import hmac
from functools import wraps

from django.http import JsonResponse
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET

from .models import AlphaCallWebhook


ALPHA_API_KEY = "iNQQsTds9bi90rcQzwVsYRtB_QzbdELUQc6mnNBIGYs"


def alpha_api_key_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        expected_key = ALPHA_API_KEY
        if not expected_key or expected_key == "PASTE_YOUR_GENERATED_KEY_HERE":
            return JsonResponse({
                "success": False,
                "message": "API authentication is not configured on the server."
            }, status=500)

        provided_key = request.headers.get("X-API-KEY")
        if not provided_key:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                provided_key = auth_header[len("Bearer "):].strip()

        if not provided_key or not hmac.compare_digest(
            provided_key.encode(), expected_key.encode()
        ):
            return JsonResponse({
                "success": False,
                "message": "Unauthorized. A valid API key is required."
            }, status=401)

        return view_func(request, *args, **kwargs)
    return _wrapped


@require_GET
@alpha_api_key_required
def alpha_api(request):
    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")

    if not start_date or not end_date:
        return JsonResponse({
            "success": False,
            "message": "start_date and end_date are required. Format: YYYY-MM-DD"
        }, status=400)

    start = parse_date(start_date)
    end = parse_date(end_date)

    if not start or not end:
        return JsonResponse({
            "success": False,
            "message": "Invalid date format. Use YYYY-MM-DD."
        }, status=400)

    if start > end:
        return JsonResponse({
            "success": False,
            "message": "start_date cannot be after end_date."
        }, status=400)

    # Filter by the date the call record was received (created_at, inclusive).
    # No limit - all matching records are returned.
    calls = AlphaCallWebhook.objects.filter(
        created_at__date__range=(start, end)
    ).order_by("created_at", "id")

    results = []
    for c in calls.iterator(chunk_size=2000):
        results.append({
            "Id": c.id,
            "UID": c.uid,
            "Agent": c.agent,
            "Phone Number": c.phone_number,
            "Call Start Time": c.call_start_time,
            "Call Connect Time": c.call_connect_time,
            "Call End Time": c.call_end_time,
            "Call Type": c.call_type,
            "Duration": c.duration,
            "Queue Id": c.queue_id,
            "Dialer Disposition": c.dialer_disposition,
            "Created At": c.created_at.isoformat() if c.created_at else None,
        })

    return JsonResponse({
        "success": True,
        "count": len(results),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "data": results,
    }, status=200)